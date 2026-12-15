"""The pipeline definition renders offline and wires the steps as intended.

Rendering uploads the step code to S3, so it runs against moto. Nothing here
starts a job: this checks the graph SageMaker would be asked to execute.
"""

import json
import sys

import boto3
import pipeline
import pytest
from conftest import REGION
from moto import mock_aws

BUCKET = "claims-artefacts"


@pytest.fixture
def role_arn():
    with mock_aws():
        boto3.client("s3", region_name=REGION).create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        trust = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "sagemaker.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                }
            ],
        }
        yield boto3.client("iam").create_role(
            RoleName="claims-triage-sagemaker", AssumeRolePolicyDocument=json.dumps(trust)
        )["Role"]["Arn"]


@pytest.fixture
def definition(role_arn):
    return json.loads(pipeline.build_pipeline(role_arn, BUCKET, REGION).definition())


def steps_by_name(definition):
    return {step["Name"]: step for step in definition["Steps"]}


def test_steps_run_in_order(definition):
    assert [(s["Name"], s["Type"]) for s in definition["Steps"]] == [
        ("Preprocess", "Processing"),
        ("Train", "Training"),
        ("Evaluate", "Processing"),
        ("CheckAuc", "Condition"),
    ]
    assert {p["Name"] for p in definition["Parameters"]} == {
        "InputDataUri",
        "MinAuc",
        "TrainingInstanceType",
        "ProcessingInstanceType",
    }


def test_training_uses_the_preprocessed_splits_and_sklearn_image(definition):
    train = steps_by_name(definition)["Train"]["Arguments"]
    channels = {
        c["ChannelName"]: c["DataSource"]["S3DataSource"]["S3Uri"] for c in train["InputDataConfig"]
    }

    assert channels["train"] == {
        "Get": "Steps.Preprocess.ProcessingOutputConfig.Outputs['train'].S3Output.S3Uri"
    }
    assert channels["validation"] == {
        "Get": "Steps.Preprocess.ProcessingOutputConfig.Outputs['validation'].S3Output.S3Uri"
    }
    assert train["AlgorithmSpecification"]["TrainingImage"].endswith(
        f"sagemaker-scikit-learn:{pipeline.SKLEARN_VERSION}-cpu-py3"
    )


def test_registration_sits_behind_the_auc_gate(definition):
    gate = steps_by_name(definition)["CheckAuc"]["Arguments"]
    condition = gate["Conditions"][0]

    assert condition["Type"] == "GreaterThanOrEqualTo"
    assert condition["LeftValue"]["Std:JsonGet"]["Path"] == "metrics.auc.value"
    assert condition["RightValue"] == {"Get": "Parameters.MinAuc"}
    assert [s["Name"] for s in gate["IfSteps"]] == ["RegisterModel"]
    assert [s["Type"] for s in gate["ElseSteps"]] == ["Fail"]


def test_registered_package_needs_approval_and_points_at_the_trained_model(definition):
    register = steps_by_name(definition)["CheckAuc"]["Arguments"]["IfSteps"][0]["Arguments"]
    container = register["InferenceSpecification"]["Containers"][0]

    assert register["ModelPackageGroupName"] == "claims-triage"
    assert register["ModelApprovalStatus"] == "PendingManualApproval"
    assert container["ModelDataUrl"] == {"Get": "Steps.Train.ModelArtifacts.S3ModelArtifacts"}
    assert container["Environment"]["SAGEMAKER_PROGRAM"] == "inference.py"
    assert container["Environment"]["SAGEMAKER_SUBMIT_DIRECTORY"] == "/opt/ml/model/code"
    assert "baseline_s3_uri" in register["CustomerMetadataProperties"]
    assert (
        register["ModelMetrics"]["ModelQuality"]["Statistics"]["ContentType"] == "application/json"
    )


def test_cli_prints_the_definition(role_arn, monkeypatch, capsys):
    monkeypatch.setenv("SAGEMAKER_ROLE_ARN", role_arn)
    monkeypatch.setenv("ARTIFACT_BUCKET", BUCKET)
    monkeypatch.setattr(sys, "argv", ["pipeline.py", "--print-definition"])

    pipeline.main()

    printed = json.loads(capsys.readouterr().out)
    assert printed["Steps"][0]["Name"] == "Preprocess"


def test_cli_upserts_then_starts_an_execution(role_arn, monkeypatch, capsys):
    monkeypatch.setenv("SAGEMAKER_ROLE_ARN", role_arn)
    monkeypatch.setenv("ARTIFACT_BUCKET", BUCKET)
    monkeypatch.setattr(sys, "argv", ["pipeline.py", "--upsert", "--start"])

    pipeline.main()
    # A second upsert must update the existing pipeline rather than fail.
    monkeypatch.setattr(sys, "argv", ["pipeline.py", "--upsert"])
    pipeline.main()

    output = capsys.readouterr().out
    assert output.count("upserted arn:aws:sagemaker:eu-central-1:") == 2
    assert "started arn:aws:sagemaker:eu-central-1:" in output
    sagemaker = boto3.client("sagemaker", region_name=REGION)
    executions = sagemaker.list_pipeline_executions(PipelineName="claims-triage")[
        "PipelineExecutionSummaries"
    ]
    assert len(executions) == 1
