"""SageMaker Pipeline for the claims-triage model.

    Preprocess -> Train -> Evaluate -> [AUC >= MinAuc] -> Register (PendingManualApproval)
                                                     \\-> Fail

A model never reaches the registry unless it clears the AUC gate, and it never
reaches an endpoint until a person approves that registry version (see
deploy_endpoint.py). The pipeline proposes; a human disposes.

    python pipeline.py --print-definition     # render the definition JSON
    python pipeline.py --upsert               # create or update the pipeline
    python pipeline.py --upsert --start       # ...and run it

Environment: SAGEMAKER_ROLE_ARN, ARTIFACT_BUCKET, AWS_REGION (default eu-central-1).
"""

import argparse
import os
from pathlib import Path

import boto3
from claim_schema import MODEL_PACKAGE_GROUP, PIPELINE_NAME
from sagemaker.core import image_uris
from sagemaker.core.processing import FrameworkProcessor
from sagemaker.core.shapes import (
    MetricsSource,
    ModelMetrics,
    ModelQuality,
    ProcessingInput,
    ProcessingOutput,
    ProcessingS3Input,
    ProcessingS3Output,
)
from sagemaker.core.training.configs import Compute, InputData, OutputDataConfig, SourceCode
from sagemaker.core.workflow.conditions import ConditionGreaterThanOrEqualTo
from sagemaker.core.workflow.execution_variables import ExecutionVariables
from sagemaker.core.workflow.functions import Join, JsonGet
from sagemaker.core.workflow.parameters import ParameterFloat, ParameterString
from sagemaker.core.workflow.pipeline_context import PipelineSession
from sagemaker.core.workflow.properties import PropertyFile
from sagemaker.mlops.workflow.condition_step import ConditionStep
from sagemaker.mlops.workflow.fail_step import FailStep
from sagemaker.mlops.workflow.model_step import ModelStep
from sagemaker.mlops.workflow.pipeline import Pipeline
from sagemaker.mlops.workflow.steps import CacheConfig, ProcessingStep, TrainingStep
from sagemaker.serve.model_builder import ModelBuilder
from sagemaker.train.model_trainer import ModelTrainer

BUNDLE_ROOT = Path(__file__).resolve().parent

# Newest scikit-learn framework image the SDK knows about. It matches the
# scikit-learn version the step scripts are tested against locally, so a model
# trained in the pipeline unpickles in the serving container.
SKLEARN_VERSION = "1.9-0"
DEFAULT_REGION = "eu-central-1"

# Only the code the training job executes is shipped; the drift job, data
# generator and deployment tooling stay out of the bundle.
IGNORE_PATTERNS = [
    ".env",
    ".git",
    "__pycache__",
    ".DS_Store",
    ".pytest_cache",
    "*.md",
    "data",
    "drift",
    "pipeline.py",
    "deploy_endpoint.py",
]

# Container paths
PROC = "/opt/ml/processing"


def build_pipeline(
    role_arn: str, bucket: str, region: str, session: PipelineSession | None = None
) -> Pipeline:
    session = session or PipelineSession(
        boto_session=boto3.Session(region_name=region), default_bucket=bucket
    )
    prefix = f"s3://{bucket}/{PIPELINE_NAME}"

    input_data_uri = ParameterString("InputDataUri", default_value=f"{prefix}/data/raw/")
    min_auc = ParameterFloat("MinAuc", default_value=0.75)
    training_instance_type = ParameterString("TrainingInstanceType", default_value="ml.m5.large")
    processing_instance_type = ParameterString(
        "ProcessingInstanceType", default_value="ml.m5.large"
    )

    # Outputs are written under the execution ID so two runs never overwrite
    # each other's artefacts and any registered model traces back to its data.
    def run_path(*parts: str) -> Join:
        return Join(
            on="/", values=[prefix, "runs", ExecutionVariables.PIPELINE_EXECUTION_ID, *parts]
        )

    # The image is CPU-only for scikit-learn, so a fixed instance type resolves
    # the right URI even though the actual type is a pipeline parameter.
    training_image = image_uris.retrieve(
        framework="sklearn",
        region=region,
        version=SKLEARN_VERSION,
        py_version="py3",
        instance_type="ml.m5.large",
        image_scope="training",
    )
    inference_image = image_uris.retrieve(
        framework="sklearn",
        region=region,
        version=SKLEARN_VERSION,
        py_version="py3",
        instance_type="ml.m5.large",
        image_scope="inference",
    )

    # Preprocessing code is uploaded under a content hash, so identical code
    # and data skip the step on re-runs. The training job's code is uploaded
    # under a timestamped prefix by the SDK, which makes its cache key unique
    # on every build, so it is deliberately not cached.
    cache = CacheConfig(enable_caching=True, expire_after="P30D")

    def processor(job: str) -> FrameworkProcessor:
        return FrameworkProcessor(
            image_uri=training_image,
            role=role_arn,
            instance_count=1,
            instance_type=processing_instance_type,
            base_job_name=f"{PIPELINE_NAME}-{job}",
            # The SDK appends <pipeline-name>/code/<hash>, so the bucket root
            # yields s3://<bucket>/claims-triage/code/...
            code_location=f"s3://{bucket}",
            sagemaker_session=session,
        )

    # FrameworkProcessor runs basename(code) from the bundle root, so the step
    # scripts are the bundle and the shared modules ride along as dependencies.
    processing_bundle = {
        "source_dir": str(BUNDLE_ROOT / "steps"),
        "dependencies": [
            str(BUNDLE_ROOT / "claim_schema.py"),
            str(BUNDLE_ROOT / "population_stability.py"),
        ],
    }

    # --- 1. Preprocess ------------------------------------------------------
    split_outputs = ["train", "validation", "test", "baseline"]
    preprocess_args = processor("preprocess").run(
        code="preprocess.py",
        **processing_bundle,
        inputs=[
            ProcessingInput(
                input_name="raw",
                s3_input=ProcessingS3Input(
                    s3_uri=input_data_uri,
                    local_path=f"{PROC}/input",
                    s3_data_type="S3Prefix",
                    s3_input_mode="File",
                ),
            )
        ],
        outputs=[
            ProcessingOutput(
                output_name=name,
                s3_output=ProcessingS3Output(
                    s3_uri=run_path(name), local_path=f"{PROC}/{name}", s3_upload_mode="EndOfJob"
                ),
            )
            for name in split_outputs
        ],
    )
    step_preprocess = ProcessingStep(
        name="Preprocess", step_args=preprocess_args, cache_config=cache
    )

    def split_uri(name: str):
        return step_preprocess.properties.ProcessingOutputConfig.Outputs[name].S3Output.S3Uri

    # --- 2. Train -----------------------------------------------------------
    trainer = ModelTrainer(
        training_image=training_image,
        source_code=SourceCode(
            source_dir=str(BUNDLE_ROOT),
            entry_script="steps/train.py",
            ignore_patterns=IGNORE_PATTERNS,
        ),
        compute=Compute(instance_type=training_instance_type, instance_count=1),
        hyperparameters={"learning_rate": 0.1, "max_iter": 200, "max_leaf_nodes": 31},
        output_data_config=OutputDataConfig(s3_output_path=f"{prefix}/models"),
        base_job_name=f"{PIPELINE_NAME}-train",
        role=role_arn,
        sagemaker_session=session,
    )
    train_args = trainer.train(
        input_data_config=[
            InputData(
                channel_name="train", data_source=split_uri("train"), content_type="text/csv"
            ),
            InputData(
                channel_name="validation",
                data_source=split_uri("validation"),
                content_type="text/csv",
            ),
        ]
    )
    step_train = TrainingStep(name="Train", step_args=train_args)
    model_artifacts = step_train.properties.ModelArtifacts.S3ModelArtifacts

    # --- 3. Evaluate --------------------------------------------------------
    evaluation_report = PropertyFile(
        name="EvaluationReport", output_name="evaluation", path="evaluation.json"
    )
    evaluate_args = processor("evaluate").run(
        code="evaluate.py",
        **processing_bundle,
        inputs=[
            ProcessingInput(
                input_name="model",
                s3_input=ProcessingS3Input(
                    s3_uri=model_artifacts,
                    local_path=f"{PROC}/model",
                    s3_data_type="S3Prefix",
                    s3_input_mode="File",
                ),
            ),
            ProcessingInput(
                input_name="test",
                s3_input=ProcessingS3Input(
                    s3_uri=split_uri("test"),
                    local_path=f"{PROC}/test",
                    s3_data_type="S3Prefix",
                    s3_input_mode="File",
                ),
            ),
        ],
        outputs=[
            ProcessingOutput(
                output_name="evaluation",
                s3_output=ProcessingS3Output(
                    s3_uri=run_path("evaluation"),
                    local_path=f"{PROC}/evaluation",
                    s3_upload_mode="EndOfJob",
                ),
            )
        ],
    )
    step_evaluate = ProcessingStep(
        name="Evaluate", step_args=evaluate_args, property_files=[evaluation_report]
    )

    # --- 4. Register (only behind the gate) ---------------------------------
    evaluation_uri = Join(
        on="/",
        values=[
            step_evaluate.properties.ProcessingOutputConfig.Outputs["evaluation"].S3Output.S3Uri,
            "evaluation.json",
        ],
    )
    model_metrics = ModelMetrics(
        model_quality=ModelQuality(
            statistics=MetricsSource(content_type="application/json", s3_uri=evaluation_uri)
        )
    )
    builder = ModelBuilder(
        s3_model_data_url=model_artifacts,
        image_uri=inference_image,
        role_arn=role_arn,
        sagemaker_session=session,
        # The handler is packed inside model.tar.gz by train.py, so the
        # container is pointed at it rather than at a separately uploaded copy.
        env_vars={
            "SAGEMAKER_PROGRAM": "inference.py",
            "SAGEMAKER_SUBMIT_DIRECTORY": "/opt/ml/model/code",
        },
    )
    register_args = builder.register(
        model_package_group_name=MODEL_PACKAGE_GROUP,
        content_types=["application/json"],
        response_types=["application/json"],
        inference_instances=["ml.m5.large"],
        transform_instances=["ml.m5.large"],
        model_metrics=model_metrics,
        approval_status="PendingManualApproval",
        # Recorded on the package so deploy_endpoint.py can publish the drift
        # baseline that belongs to exactly this model version.
        customer_metadata_properties={
            "baseline_s3_uri": Join(on="/", values=[split_uri("baseline"), "baseline.json"])
        },
    )
    step_register = ModelStep(name="RegisterModel", step_args=register_args)

    step_fail = FailStep(
        name="AucBelowThreshold",
        error_message=Join(on=" ", values=["Test AUC is below the MinAuc gate of", min_auc]),
    )
    step_gate = ConditionStep(
        name="CheckAuc",
        conditions=[
            ConditionGreaterThanOrEqualTo(
                left=JsonGet(
                    step_name=step_evaluate.name,
                    property_file=evaluation_report,
                    json_path="metrics.auc.value",
                ),
                right=min_auc,
            )
        ],
        if_steps=[step_register],
        else_steps=[step_fail],
    )

    return Pipeline(
        name=PIPELINE_NAME,
        parameters=[input_data_uri, min_auc, training_instance_type, processing_instance_type],
        steps=[step_preprocess, step_train, step_evaluate, step_gate],
        sagemaker_session=session,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--print-definition", action="store_true", help="print the pipeline definition JSON"
    )
    parser.add_argument("--upsert", action="store_true", help="create or update the pipeline")
    parser.add_argument("--start", action="store_true", help="start an execution")
    args = parser.parse_args()
    if not (args.print_definition or args.upsert or args.start):
        parser.error("choose at least one of --print-definition, --upsert, --start")

    role_arn = os.environ["SAGEMAKER_ROLE_ARN"]
    bucket = os.environ["ARTIFACT_BUCKET"]
    region = os.environ.get("AWS_REGION", DEFAULT_REGION)

    pipeline = build_pipeline(role_arn, bucket, region)

    if args.print_definition:
        print(pipeline.definition())
    if args.upsert:
        response = pipeline.upsert(
            role_arn=role_arn, description="Claims-triage training and registration"
        )
        print(f"upserted {response['PipelineArn']}")
    if args.start:
        execution = pipeline.start()
        print(f"started {execution.arn}")


if __name__ == "__main__":
    main()
