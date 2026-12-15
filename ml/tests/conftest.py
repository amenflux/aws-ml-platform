"""Shared fixtures.

AWS is the only thing faked: moto or botocore's Stubber stand in for the AWS
APIs. Everything else — data generation, the step scripts, the model, the PSI
maths — runs for real.
"""

import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

# Set before any boto3 client exists, so no test can reach a real account even
# if a developer's shell has credentials or a profile configured.
os.environ.update(
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    AWS_SESSION_TOKEN="testing",
    AWS_DEFAULT_REGION="eu-central-1",
    AWS_REGION="eu-central-1",
    # The SDK checks roles with iam:SimulatePrincipalPolicy, which moto does
    # not implement. The check is advisory; IAM itself enforces at run time.
    SAGEMAKER_VALIDATE_ROLE="false",
)
os.environ.pop("AWS_PROFILE", None)

ROOT = Path(__file__).resolve().parent.parent / "claims_triage"
STEPS = ROOT / "steps"
REGION = "eu-central-1"


def run_script(script: Path, *args, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run a step script as its own process, the way the container runs it."""
    return subprocess.run(
        [sys.executable, str(script), *map(str, args)],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )


def check(result: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return result


@pytest.fixture(scope="session")
def pipeline_run(tmp_path_factory):
    """generate -> preprocess -> train -> evaluate, once, laid out like SageMaker."""
    work = tmp_path_factory.mktemp("run")
    raw, processed, model_dir, evaluation = (
        work / "raw",
        work / "processing",
        work / "model",
        work / "evaluation",
    )

    check(
        run_script(ROOT / "data" / "generate.py", "--rows", 12_000, "--output", raw / "claims.csv")
    )
    check(run_script(STEPS / "preprocess.py", "--input-dir", raw, "--output-dir", processed))

    # Training reads its inputs from SM_* variables, as in a training job.
    check(
        run_script(
            STEPS / "train.py",
            "--max_iter",
            150,
            env={
                "SM_MODEL_DIR": str(model_dir),
                "SM_CHANNEL_TRAIN": str(processed / "train"),
                "SM_CHANNEL_VALIDATION": str(processed / "validation"),
            },
        )
    )

    # SageMaker hands the evaluation step the compressed artefact, not the
    # directory, so the test does too.
    model_input = work / "model-input"
    model_input.mkdir()
    with tarfile.open(model_input / "model.tar.gz", "w:gz") as tar:
        for item in model_dir.iterdir():
            tar.add(item, arcname=item.name)
    check(
        run_script(
            STEPS / "evaluate.py",
            "--model-dir",
            model_input,
            "--test-dir",
            processed / "test",
            "--output-dir",
            evaluation,
        )
    )

    return {
        "raw": raw,
        "processed": processed,
        "model_dir": model_dir,
        "model_archive": model_input / "model.tar.gz",
        "evaluation": evaluation / "evaluation.json",
    }
