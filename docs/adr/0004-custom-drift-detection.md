# 4. Feature drift is computed by our own job

**Status:** accepted

## Context

The claims-triage model is served from a SageMaker serverless endpoint, which scales to zero and suits its bursty traffic. The obvious managed option, SageMaker Model Monitor, is not available here. It is [closed to new customers](https://docs.aws.amazon.com/sagemaker/latest/dg/model-monitor-availability-change.md), and it never supported serverless endpoints, because they have no data capture.

## Decision

- The inference API logs every scored claim as one JSON line (`event: claim_scored`) with the exact features sent to the model.
- The training pipeline stores a per-feature baseline (quantile bins and proportions) with every model package. Promotion copies the serving model's baseline to a fixed location.
- A daily CronJob queries the last 24 hours of `claim_scored` events with CloudWatch Logs Insights, computes the Population Stability Index per feature, and publishes `FeatureDriftPSI`, `MaxFeatureDriftPSI` and `SampleCount` to CloudWatch. Daily rather than hourly because Logs Insights bills every byte in the queried window: hourly runs over 24 hours would scan each hour of logs 24 times.
- A CloudWatch alarm fires above PSI 0.2. A second alarm fires if the job stops reporting.

## Consequences

- No extra infrastructure on the request path. The API already logs, and the log pipeline already exists.
- Logs Insights returns at most 10,000 rows per query. That is enough for this traffic. Beyond it, the path is Firehose → S3 → Athena, with the same PSI code.
- Prediction drift (the routing split) is watched live in Prometheus. It usually moves first, and the daily job says which input caused it.
- Binning and PSI live in one module (`population_stability.py`) used by both the training pipeline and the job, so the baseline and the live data are binned identically.
