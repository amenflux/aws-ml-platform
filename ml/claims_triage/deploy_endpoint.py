"""Promote an approved claims-triage model to the serverless endpoint.

The pipeline only ever registers models as PendingManualApproval. A reviewer
approves a version in the Model Registry; this script then serves it:

    model package (Approved) -> Model -> EndpointConfig (serverless) -> Endpoint
                             -> its drift baseline -> serving/baseline.json

Only the newest Approved version is deployed unless --model-package-arn names
one, which is also how a rollback works: point it at the previous version.

    python deploy_endpoint.py
    python deploy_endpoint.py --model-package-arn arn:aws:sagemaker:...:model-package/claims-triage/7

Environment: SAGEMAKER_ROLE_ARN, SERVING_BASELINE_S3_URI, AWS_REGION (default
eu-central-1), CLAIMS_ENDPOINT_NAME (default claims-triage).
"""

import argparse
import os
import sys
from datetime import UTC, datetime
from urllib.parse import urlparse

import boto3
from botocore.exceptions import ClientError
from claim_schema import ENDPOINT_NAME, MODEL_PACKAGE_GROUP

# Serverless capacity: memory also sets the vCPU share. 2 GB loads the
# scikit-learn container comfortably; 5 concurrent invocations caps the bill
# and is plenty for claims arriving one at a time from the API.
MEMORY_MB = 2048
MAX_CONCURRENCY = 5


def latest_approved_package(sagemaker) -> str:
    response = sagemaker.list_model_packages(
        ModelPackageGroupName=MODEL_PACKAGE_GROUP,
        ModelApprovalStatus="Approved",
        SortBy="CreationTime",
        SortOrder="Descending",
        MaxResults=1,
    )
    packages = response["ModelPackageSummaryList"]
    if not packages:
        raise SystemExit(
            f"no Approved model package in group {MODEL_PACKAGE_GROUP!r}; approve one in the Model Registry"
        )
    return packages[0]["ModelPackageArn"]


def endpoint_exists(sagemaker, name: str) -> bool:
    try:
        sagemaker.describe_endpoint(EndpointName=name)
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ValidationException":
            return False
        raise


def deploy(
    sagemaker, s3, package_arn: str, role_arn: str, serving_baseline_uri: str, endpoint_name: str
) -> dict:
    package = sagemaker.describe_model_package(ModelPackageName=package_arn)
    # Re-checked even for an explicit ARN: approval is the control that keeps
    # an unreviewed model away from claims.
    if package["ModelApprovalStatus"] != "Approved":
        raise SystemExit(f"{package_arn} is {package['ModelApprovalStatus']}, not Approved")

    version = package.get("ModelPackageVersion", "x")
    suffix = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    model_name = f"{endpoint_name}-v{version}-{suffix}"
    tags = [{"Key": "model-package-arn", "Value": package_arn}]

    # Creating the model from the package (rather than copying its image and
    # artefact) keeps lineage: the endpoint traces back to the registry entry.
    sagemaker.create_model(
        ModelName=model_name,
        ExecutionRoleArn=role_arn,
        PrimaryContainer={"ModelPackageName": package_arn},
        Tags=tags,
    )
    sagemaker.create_endpoint_config(
        EndpointConfigName=model_name,
        ProductionVariants=[
            {
                "VariantName": "AllTraffic",
                "ModelName": model_name,
                "ServerlessConfig": {
                    "MemorySizeInMB": MEMORY_MB,
                    "MaxConcurrency": MAX_CONCURRENCY,
                },
            }
        ],
        Tags=tags,
    )

    if endpoint_exists(sagemaker, endpoint_name):
        # SageMaker swaps configs behind the endpoint name, so callers see no
        # change and the old model keeps serving until the new one is ready.
        sagemaker.update_endpoint(EndpointName=endpoint_name, EndpointConfigName=model_name)
        action = "updated"
    else:
        sagemaker.create_endpoint(
            EndpointName=endpoint_name, EndpointConfigName=model_name, Tags=tags
        )
        action = "created"

    sagemaker.get_waiter("endpoint_in_service").wait(EndpointName=endpoint_name)

    # The drift job compares live traffic with the baseline of the model that
    # is actually serving, so the baseline is switched only once it serves.
    baseline_uri = package.get("CustomerMetadataProperties", {}).get("baseline_s3_uri")
    if baseline_uri:
        source = urlparse(baseline_uri)
        target = urlparse(serving_baseline_uri)
        s3.copy_object(
            CopySource={"Bucket": source.netloc, "Key": source.path.lstrip("/")},
            Bucket=target.netloc,
            Key=target.path.lstrip("/"),
        )
    else:
        print(
            f"warning: {package_arn} records no baseline_s3_uri; drift baseline left unchanged",
            file=sys.stderr,
        )

    return {
        "action": action,
        "endpoint": endpoint_name,
        "model": model_name,
        "package": package_arn,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--model-package-arn", help="deploy this version instead of the newest Approved one"
    )
    args = parser.parse_args()

    session = boto3.Session(region_name=os.getenv("AWS_REGION", "eu-central-1"))
    sagemaker, s3 = session.client("sagemaker"), session.client("s3")
    package_arn = args.model_package_arn or latest_approved_package(sagemaker)

    result = deploy(
        sagemaker,
        s3,
        package_arn,
        role_arn=os.environ["SAGEMAKER_ROLE_ARN"],
        # Both owned by Terraform, which also scopes the IAM that allows them.
        serving_baseline_uri=os.environ["SERVING_BASELINE_S3_URI"],
        endpoint_name=os.getenv("CLAIMS_ENDPOINT_NAME", ENDPOINT_NAME),
    )
    print(
        f"{result['action']} endpoint {result['endpoint']} with {result['model']} from {result['package']}"
    )


if __name__ == "__main__":
    main()
