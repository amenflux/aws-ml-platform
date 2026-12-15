"""Daily feature-drift check for the claims-triage model.

Runs as a Kubernetes CronJob. It compares what the model is being asked to
score now with what it was trained on, and publishes the gap to CloudWatch,
where an alarm decides whether a person needs to look.

    baseline.json (S3)  ─┐
                         ├─> PSI per feature ─> CloudWatch metrics ─> alarm
    claim_scored logs  ──┘   (Logs Insights, last LOOKBACK_HOURS)

Why not SageMaker Model Monitor: it is closed to new customers and never
supported serverless endpoints. The inference API already logs every scored
claim, so the logs are the capture.

Environment
    BASELINE_S3_URI   s3://<bucket>/claims-triage/serving/baseline.json
    LOG_GROUP         CloudWatch log group holding the inference API's logs
    LOOKBACK_HOURS    window to analyse (default 24)
    METRIC_NAMESPACE  default ClaimsTriage
    MIN_SAMPLES       below this, PSI is too noisy to publish (default 200)
    AWS_REGION        default eu-central-1
"""

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import boto3

# Run as `python -m drift.drift_job` from the directory holding claim_schema.py
# and population_stability.py: /app in the image, ml/claims_triage in the tree.
from claim_schema import FEATURES
from population_stability import bin_proportions, psi

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("drift")

EVENT = "claim_scored"

# Logs Insights returns at most 10,000 rows per query. Sorting newest first
# means a busy day is sampled from its most recent traffic rather than failing.
# Past that volume, ship the events to S3 (Firehose) and compute over Athena.
MAX_ROWS = 10_000
QUERY = f"""fields @timestamp, @message
| filter @message like /{EVENT}/
| sort @timestamp desc
| limit {MAX_ROWS}"""


@dataclass(frozen=True)
class Settings:
    baseline_s3_uri: str
    log_group: str
    lookback_hours: float = 24
    namespace: str = "ClaimsTriage"
    min_samples: int = 200
    query_timeout_seconds: float = 300
    poll_interval_seconds: float = 2

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            baseline_s3_uri=os.environ["BASELINE_S3_URI"],
            log_group=os.environ["LOG_GROUP"],
            lookback_hours=float(os.getenv("LOOKBACK_HOURS", cls.lookback_hours)),
            namespace=os.getenv("METRIC_NAMESPACE", cls.namespace),
            min_samples=int(os.getenv("MIN_SAMPLES", cls.min_samples)),
            query_timeout_seconds=float(
                os.getenv("QUERY_TIMEOUT_SECONDS", cls.query_timeout_seconds)
            ),
        )


def load_baseline(s3, uri: str) -> dict:
    parsed = urlparse(uri)
    body = s3.get_object(Bucket=parsed.netloc, Key=parsed.path.lstrip("/"))["Body"].read()
    return json.loads(body)


def parse_event(message: str) -> dict | None:
    """Return the claim_scored event inside a log message, or None.

    Depending on the log agent's parser the API's JSON line arrives as-is,
    merged into the agent's record, or as a string under "log" alongside
    Kubernetes metadata. All three are handled; anything else is skipped.
    """
    try:
        record = json.loads(message)
    except (TypeError, ValueError):
        start = message.find("{") if isinstance(message, str) else -1
        if start < 0:
            return None
        try:
            record = json.loads(message[start:])
        except ValueError:
            return None

    if not isinstance(record, dict):
        return None
    if record.get("event") == EVENT:
        return record
    inner = record.get("log")
    if isinstance(inner, str):
        try:
            nested = json.loads(inner)
        except ValueError:
            return None
        if isinstance(nested, dict) and nested.get("event") == EVENT:
            return nested
    return None


def fetch_events(logs, settings: Settings, now: datetime) -> list[dict]:
    start = now - timedelta(hours=settings.lookback_hours)
    query_id = logs.start_query(
        logGroupName=settings.log_group,
        startTime=int(start.timestamp()),
        endTime=int(now.timestamp()),
        queryString=QUERY,
        limit=MAX_ROWS,
    )["queryId"]

    deadline = time.monotonic() + settings.query_timeout_seconds
    while True:
        response = logs.get_query_results(queryId=query_id)
        status = response["status"]
        if status == "Complete":
            break
        if status in ("Failed", "Cancelled", "Timeout", "Unknown"):
            raise RuntimeError(f"Logs Insights query {query_id} ended with status {status}")
        if time.monotonic() > deadline:
            logs.stop_query(queryId=query_id)
            raise TimeoutError(
                f"Logs Insights query {query_id} did not finish in {settings.query_timeout_seconds}s"
            )
        time.sleep(settings.poll_interval_seconds)

    rows = response["results"]
    if len(rows) >= MAX_ROWS:
        log.warning(
            f"query returned the {MAX_ROWS}-row cap; drift is computed on the most recent {MAX_ROWS} claims"
        )

    events = []
    for row in rows:
        message = next((f["value"] for f in row if f["field"] == "@message"), None)
        event = parse_event(message) if message is not None else None
        if event is not None:
            events.append(event)
    return events


def compute_drift(baseline: dict, events: list[dict]) -> dict[str, float]:
    """PSI per feature. Events missing a feature are skipped for that feature only."""
    drift = {}
    for name in FEATURES:
        reference = baseline["features"][name]
        values = []
        for event in events:
            value = event.get("features", {}).get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values.append(value)
        drift[name] = psi(reference["expected"], bin_proportions(values, reference["bin_edges"]))
    return drift


def publish(
    cloudwatch, settings: Settings, drift: dict[str, float] | None, samples: int, now: datetime
) -> None:
    # The sample count is always published: an alarm on it catches the silent
    # failure where scoring stops, or its logs stop arriving.
    metric_data = [
        {"MetricName": "SampleCount", "Value": samples, "Unit": "Count", "Timestamp": now}
    ]
    if drift is not None:
        metric_data += [
            {
                "MetricName": "FeatureDriftPSI",
                "Dimensions": [{"Name": "Feature", "Value": name}],
                "Value": value,
                "Unit": "None",
                "Timestamp": now,
            }
            for name, value in drift.items()
        ]
        metric_data.append(
            {
                "MetricName": "MaxFeatureDriftPSI",
                "Value": max(drift.values()),
                "Unit": "None",
                "Timestamp": now,
            }
        )
    cloudwatch.put_metric_data(Namespace=settings.namespace, MetricData=metric_data)


def run(s3, logs, cloudwatch, settings: Settings, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    baseline = load_baseline(s3, settings.baseline_s3_uri)
    events = fetch_events(logs, settings, now)
    samples = len(events)

    if samples < settings.min_samples:
        # A handful of claims can look wildly different from training data by
        # chance alone; publishing that PSI would page someone for nothing.
        log.info(f"samples={samples} below min_samples={settings.min_samples}; PSI not published")
        publish(cloudwatch, settings, None, samples, now)
        return {"samples": samples, "drift": None}

    drift = compute_drift(baseline, events)
    publish(cloudwatch, settings, drift, samples, now)
    worst = max(drift, key=drift.get)
    log.info(
        f"samples={samples} max_psi={drift[worst]:.4f} worst_feature={worst} "
        + " ".join(f"psi_{k}={v:.4f}" for k, v in drift.items())
    )
    return {"samples": samples, "drift": drift}


def main() -> None:
    settings = Settings.from_env()
    session = boto3.Session(region_name=os.getenv("AWS_REGION", "eu-central-1"))
    run(session.client("s3"), session.client("logs"), session.client("cloudwatch"), settings)


if __name__ == "__main__":
    main()
