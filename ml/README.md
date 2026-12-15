# Claims-triage model

A classifier that scores incoming motor claims for whether a handler should
review them before payment, trained and promoted through SageMaker and watched
for drift from the cluster.

```
SageMaker Pipeline "claims-triage"
  Preprocess ──> Train ──> Evaluate ──> AUC >= MinAuc ? ──yes──> Register (PendingManualApproval)
  split + baseline  sklearn   test AUC                 └──no───> Fail

Model Registry ──(human approves)──> deploy_endpoint.py ──> serverless endpoint "claims-triage"
                                                        └─> serving/baseline.json

inference API ──logs claim_scored──> CloudWatch Logs ──> drift CronJob ──> ClaimsTriage/* metrics ──> alarm
```

## Layout

| Path | Runs where | What it does |
|---|---|---|
| `claims_triage/claim_schema.py` | everywhere | Feature names and order — the one contract every component imports |
| `claims_triage/data/generate.py` | laptop / CI | Seeded synthetic claims dataset (real claims are personal data) |
| `claims_triage/steps/` | SageMaker containers | `preprocess.py`, `train.py`, `evaluate.py`, and the serving handler `inference.py` |
| `claims_triage/pipeline.py` | CI | Builds, upserts and starts the pipeline (SageMaker Python SDK v3) |
| `claims_triage/deploy_endpoint.py` | CI, after approval | Serves the newest Approved model version |
| `claims_triage/drift/` | Kubernetes CronJob | PSI per feature, published to CloudWatch |
| `claims_triage/population_stability.py` | Preprocess step and drift job | Baseline binning and PSI, shared so both sides bin identically |

## Run it locally

The step scripts are plain Python with container paths as defaults, so the
whole training flow runs on a laptop:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

cd claims_triage
python data/generate.py --output /tmp/claims/raw/claims.csv
python steps/preprocess.py --input-dir /tmp/claims/raw --output-dir /tmp/claims/processing
SM_MODEL_DIR=/tmp/claims/model \
SM_CHANNEL_TRAIN=/tmp/claims/processing/train \
SM_CHANNEL_VALIDATION=/tmp/claims/processing/validation \
  python steps/train.py
python steps/evaluate.py --model-dir /tmp/claims/model \
  --test-dir /tmp/claims/processing/test --output-dir /tmp/claims/evaluation
```

Tests (`pytest` from this directory) run the same flow end to end, load the
model through the serving handler as the endpoint would, render the pipeline
definition and exercise promotion and the drift job. AWS is the only thing
faked — moto, or botocore's Stubber where moto has gaps.

## Pipeline

```bash
export SAGEMAKER_ROLE_ARN=... ARTIFACT_BUCKET=... AWS_REGION=eu-central-1
python claims_triage/pipeline.py --print-definition   # inspect the graph
python claims_triage/pipeline.py --upsert --start     # deploy the definition and run it
```

Parameters: `InputDataUri` (default `s3://$ARTIFACT_BUCKET/claims-triage/data/raw/`),
`MinAuc` (0.75), `TrainingInstanceType`, `ProcessingInstanceType` (ml.m5.large).

Images: the SageMaker scikit-learn framework container **1.9-0**, the newest
the SDK ships. Local tests pin scikit-learn 1.9.1, so a model trained in the
pipeline unpickles identically on the endpoint.

The serving handler is packed into `model.tar.gz` by `train.py`, so code and
weights are versioned together and registration needs no repack job.

## Promotion

The pipeline never deploys. It registers a version as `PendingManualApproval`
with its evaluation report attached. A reviewer approves it in the Model
Registry (Studio, or `aws sagemaker update-model-package`), then:

```bash
python claims_triage/deploy_endpoint.py                          # newest Approved version
python claims_triage/deploy_endpoint.py --model-package-arn ...  # a specific one, e.g. a rollback
```

The script refuses anything not Approved, creates the model from the package
(keeping lineage back to the registry), swaps a serverless endpoint config
(2 GB, max concurrency 5) behind the stable endpoint name, waits for
`InService`, and only then publishes that version's drift baseline to
`$SERVING_BASELINE_S3_URI`. Terraform owns that location (and the endpoint
name) and publishes both with the rest of the deploy configuration.

## Drift detection

SageMaker Model Monitor is not an option: it is closed to new customers, and
it never supported serverless endpoints (no data capture). The inference API
already logs one `claim_scored` JSON line per scored claim, so those logs are
the capture.

The drift job runs daily as a CronJob. It reads the serving baseline (training
split quantile bins), pulls the last 24 h of `claim_scored` events through
CloudWatch Logs Insights, and publishes to namespace `ClaimsTriage`:

| Metric | Dimensions | Meaning |
|---|---|---|
| `FeatureDriftPSI` | `Feature` | Population Stability Index per feature |
| `MaxFeatureDriftPSI` | — | Worst feature; the alarm watches this (> 0.2 = shifted) |
| `SampleCount` | — | Claims analysed; always published, so "no traffic / no logs" is alarmable |

Below `MIN_SAMPLES` (200) PSI is not published — a small sample differs from
training data by chance.

**Scale limit.** A Logs Insights query returns at most 10,000 rows; the job
takes the most recent 10,000 claims and logs a warning when it hits the cap.
Past that volume the capture should move off the logs: Firehose from the API
to S3, partitioned by day, with PSI computed over Athena.

Build the image from `claims_triage/` so the shared contract is in context:

```bash
docker build -f ml/claims_triage/drift/Dockerfile -t claims-drift ml/claims_triage
```
