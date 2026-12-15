"""Promotion from the Model Registry to the serverless endpoint.

moto backs the first-deploy path. It does not implement UpdateEndpoint, so the
redeploy path stubs the SageMaker API at the client and asserts the calls.
"""

import json
from datetime import UTC, datetime

import boto3
import botocore.waiter
import deploy_endpoint
import pytest
from botocore.stub import ANY, Stubber
from conftest import REGION
from moto import mock_aws

ROLE = "arn:aws:iam::123456789012:role/claims-triage-sagemaker"
BUCKET = "claims-artefacts"
RUN_BASELINE = "claims-triage/runs/exec-1/baseline/baseline.json"
SERVING_KEY = "claims-triage/serving/baseline.json"
SERVING_URI = f"s3://{BUCKET}/{SERVING_KEY}"
IMAGE = "492215442770.dkr.ecr.eu-central-1.amazonaws.com/sagemaker-scikit-learn:1.9-0-cpu-py3"


def register(sagemaker, status: str) -> str:
    return sagemaker.create_model_package(
        ModelPackageGroupName="claims-triage",
        ModelApprovalStatus=status,
        InferenceSpecification={
            "Containers": [
                {"Image": IMAGE, "ModelDataUrl": f"s3://{BUCKET}/claims-triage/models/model.tar.gz"}
            ],
            "SupportedContentTypes": ["application/json"],
            "SupportedResponseMIMETypes": ["application/json"],
        },
        CustomerMetadataProperties={"baseline_s3_uri": f"s3://{BUCKET}/{RUN_BASELINE}"},
    )["ModelPackageArn"]


@pytest.fixture
def aws():
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        s3.put_object(
            Bucket=BUCKET, Key=RUN_BASELINE, Body=json.dumps({"features": {"claim_amount": {}}})
        )
        sagemaker = boto3.client("sagemaker", region_name=REGION)
        sagemaker.create_model_package_group(ModelPackageGroupName="claims-triage")
        yield sagemaker, s3


def test_first_deploy_creates_a_serverless_endpoint_and_publishes_its_baseline(aws):
    sagemaker, s3 = aws
    package = register(sagemaker, "Approved")

    result = deploy_endpoint.deploy(sagemaker, s3, package, ROLE, SERVING_URI, "claims-triage")

    assert result["action"] == "created"
    endpoint = sagemaker.describe_endpoint(EndpointName="claims-triage")
    assert endpoint["EndpointStatus"] == "InService"
    variant = sagemaker.describe_endpoint_config(EndpointConfigName=endpoint["EndpointConfigName"])[
        "ProductionVariants"
    ][0]
    assert variant["ServerlessConfig"] == {"MemorySizeInMB": 2048, "MaxConcurrency": 5}
    served_baseline = s3.get_object(Bucket=BUCKET, Key=SERVING_KEY)["Body"].read()
    assert json.loads(served_baseline) == {"features": {"claim_amount": {}}}


def test_newest_approved_version_wins_over_newer_pending_one(aws):
    sagemaker, _ = aws
    approved = register(sagemaker, "Approved")
    register(sagemaker, "PendingManualApproval")

    assert deploy_endpoint.latest_approved_package(sagemaker) == approved


def test_unapproved_package_is_refused_even_when_named_explicitly(aws):
    sagemaker, s3 = aws
    pending = register(sagemaker, "PendingManualApproval")

    with pytest.raises(SystemExit, match="not Approved"):
        deploy_endpoint.deploy(sagemaker, s3, pending, ROLE, SERVING_URI, "claims-triage")
    assert sagemaker.list_endpoints()["Endpoints"] == []


def test_empty_registry_is_an_error(aws):
    sagemaker, _ = aws
    with pytest.raises(SystemExit, match="no Approved model package"):
        deploy_endpoint.latest_approved_package(sagemaker)


def test_redeploy_swaps_the_config_behind_the_existing_endpoint(aws, monkeypatch):
    _, s3 = aws
    package = "arn:aws:sagemaker:eu-central-1:123456789012:model-package/claims-triage/8"
    now = datetime(2026, 12, 15, tzinfo=UTC)
    endpoint = {
        "EndpointName": "claims-triage",
        "EndpointArn": "arn:aws:sagemaker:eu-central-1:123456789012:endpoint/claims-triage",
        "EndpointConfigName": "claims-triage-v7-20261201-090000",
        "CreationTime": now,
        "LastModifiedTime": now,
    }

    sagemaker = boto3.client("sagemaker", region_name=REGION)
    stub = Stubber(sagemaker)
    stub.add_response(
        "describe_model_package",
        {
            "ModelPackageName": "claims-triage",
            "ModelPackageArn": package,
            "ModelPackageVersion": 8,
            "ModelApprovalStatus": "Approved",
            "CreationTime": now,
            "ModelPackageStatus": "Completed",
            "ModelPackageStatusDetails": {"ValidationStatuses": []},
            "CustomerMetadataProperties": {"baseline_s3_uri": f"s3://{BUCKET}/{RUN_BASELINE}"},
        },
        {"ModelPackageName": package},
    )
    stub.add_response(
        "create_model",
        {"ModelArn": "arn:aws:sagemaker:eu-central-1:123456789012:model/claims-triage-v8"},
        {
            "ModelName": ANY,
            "ExecutionRoleArn": ROLE,
            "PrimaryContainer": {"ModelPackageName": package},
            "Tags": ANY,
        },
    )
    stub.add_response(
        "create_endpoint_config",
        {
            "EndpointConfigArn": "arn:aws:sagemaker:eu-central-1:123456789012:endpoint-config/claims-triage-v8"
        },
        {"EndpointConfigName": ANY, "ProductionVariants": ANY, "Tags": ANY},
    )
    stub.add_response(
        "describe_endpoint",
        {**endpoint, "EndpointStatus": "InService"},
        {"EndpointName": "claims-triage"},
    )
    stub.add_response(
        "update_endpoint",
        {"EndpointArn": endpoint["EndpointArn"]},
        {"EndpointName": "claims-triage", "EndpointConfigName": ANY},
    )
    # The waiter polls until the new config is serving.
    stub.add_response(
        "describe_endpoint",
        {**endpoint, "EndpointStatus": "Updating"},
        {"EndpointName": "claims-triage"},
    )
    stub.add_response(
        "describe_endpoint",
        {**endpoint, "EndpointStatus": "InService"},
        {"EndpointName": "claims-triage"},
    )
    stub.activate()

    # Don't wait the waiter's real 30 s between polls.
    monkeypatch.setattr(botocore.waiter.time, "sleep", lambda _seconds: None)

    result = deploy_endpoint.deploy(sagemaker, s3, package, ROLE, SERVING_URI, "claims-triage")

    stub.assert_no_pending_responses()
    assert result["action"] == "updated"
    assert result["model"].startswith("claims-triage-v8-")
    assert s3.get_object(Bucket=BUCKET, Key=SERVING_KEY)["Body"].read()
