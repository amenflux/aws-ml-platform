"""The drift job end to end: baseline from S3, events from Logs Insights,
metrics to CloudWatch. S3 and CloudWatch are moto; Logs Insights is stubbed
because its query engine is not something moto emulates faithfully.
"""

import json
from datetime import UTC, datetime, timedelta

import boto3
import pandas as pd
import pytest
from botocore.stub import ANY, Stubber
from claim_schema import FEATURES
from conftest import REGION
from drift.drift_job import MAX_ROWS, QUERY, Settings, parse_event, run
from moto import mock_aws
from population_stability import build_baseline

NOW = datetime(2026, 12, 15, 6, 0, tzinfo=UTC)
BUCKET = "claims-artefacts"
BASELINE_URI = f"s3://{BUCKET}/claims-triage/serving/baseline.json"


def scored_line(features: dict) -> str:
    """The exact line the inference API logs for every scored claim."""
    return json.dumps(
        {
            "event": "claim_scored",
            "features": features,
            "needs_review_probability": 0.1,
            "endpoint": "claims-triage",
        }
    )


def as_log_shapes(lines: list[str]) -> list[str]:
    """Spread events over the three shapes the log agent can produce."""
    shaped = []
    for i, line in enumerate(lines):
        if i % 3 == 0:
            shaped.append(line)
        elif i % 3 == 1:
            shaped.append(
                json.dumps(
                    {"log": line + "\n", "stream": "stdout", "kubernetes": {"pod_name": "api-0"}}
                )
            )
        else:
            shaped.append("2026-12-15T05:59:59Z stdout F " + line)
    return shaped


def insights_rows(messages: list[str]) -> list[list[dict]]:
    return [
        [
            {"field": "@timestamp", "value": "2026-12-15 05:00:00.000"},
            {"field": "@message", "value": m},
        ]
        for m in messages
    ]


@pytest.fixture
def training_frame(pipeline_run):
    return pd.read_csv(pipeline_run["processed"] / "train" / "train.csv")


@pytest.fixture
def aws(training_frame):
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        s3.put_object(
            Bucket=BUCKET,
            Key="claims-triage/serving/baseline.json",
            Body=json.dumps(build_baseline(training_frame, FEATURES)),
        )
        yield s3, boto3.client("cloudwatch", region_name=REGION)


def stubbed_logs(messages: list[str], settings: Settings):
    logs = boto3.client("logs", region_name=REGION)
    stub = Stubber(logs)
    stub.add_response(
        "start_query",
        {"queryId": "q-1"},
        {
            "logGroupName": settings.log_group,
            "startTime": int((NOW - timedelta(hours=settings.lookback_hours)).timestamp()),
            "endTime": int(NOW.timestamp()),
            "queryString": QUERY,
            "limit": MAX_ROWS,
        },
    )
    stub.add_response("get_query_results", {"status": "Running", "results": []}, {"queryId": "q-1"})
    stub.add_response(
        "get_query_results",
        {"status": "Complete", "results": insights_rows(messages)},
        {"queryId": "q-1"},
    )
    stub.activate()
    return logs, stub


def settings(**overrides) -> Settings:
    return Settings(
        baseline_s3_uri=BASELINE_URI,
        log_group="/aws/containerinsights/platform/application",
        poll_interval_seconds=0,
        **overrides,
    )


def published(cloudwatch, metric: str, dimensions=None) -> float | None:
    points = cloudwatch.get_metric_statistics(
        Namespace="ClaimsTriage",
        MetricName=metric,
        Dimensions=dimensions or [],
        StartTime=NOW - timedelta(minutes=5),
        EndTime=NOW + timedelta(minutes=5),
        Period=60,
        Statistics=["Maximum"],
    )["Datapoints"]
    return points[0]["Maximum"] if points else None


def test_live_traffic_like_training_data_is_stable(aws, training_frame):
    s3, cloudwatch = aws
    config = settings()
    live = training_frame.sample(1_500, random_state=1)[FEATURES].to_dict("records")
    logs, stub = stubbed_logs(as_log_shapes([scored_line(f) for f in live]), config)

    result = run(s3, logs, cloudwatch, config, now=NOW)

    stub.assert_no_pending_responses()
    assert result["samples"] == 1_500
    assert max(result["drift"].values()) < 0.1
    assert published(cloudwatch, "SampleCount") == 1_500
    assert published(cloudwatch, "MaxFeatureDriftPSI") < 0.1
    for name in FEATURES:
        assert (
            published(cloudwatch, "FeatureDriftPSI", [{"Name": "Feature", "Value": name}])
            is not None
        )


def test_inflated_claim_amounts_raise_the_alarm_metric(aws, training_frame):
    s3, cloudwatch = aws
    config = settings()
    live = training_frame.sample(1_500, random_state=2)[FEATURES].copy()
    live["claim_amount"] = live["claim_amount"] * 2.5
    logs, _ = stubbed_logs([scored_line(f) for f in live.to_dict("records")], config)

    result = run(s3, logs, cloudwatch, config, now=NOW)

    assert max(result["drift"], key=result["drift"].get) == "claim_amount"
    assert result["drift"]["claim_amount"] > 0.2
    assert published(cloudwatch, "MaxFeatureDriftPSI") > 0.2


def test_too_few_samples_publishes_only_the_count(aws, training_frame):
    s3, cloudwatch = aws
    config = settings(min_samples=200)
    live = training_frame.sample(50, random_state=3)[FEATURES].to_dict("records")
    logs, _ = stubbed_logs([scored_line(f) for f in live], config)

    result = run(s3, logs, cloudwatch, config, now=NOW)

    assert result == {"samples": 50, "drift": None}
    assert published(cloudwatch, "SampleCount") == 50
    assert published(cloudwatch, "MaxFeatureDriftPSI") is None


def test_failed_query_fails_the_job(aws):
    s3, cloudwatch = aws
    logs = boto3.client("logs", region_name=REGION)
    stub = Stubber(logs)
    stub.add_response(
        "start_query",
        {"queryId": "q-2"},
        {"logGroupName": ANY, "startTime": ANY, "endTime": ANY, "queryString": ANY, "limit": ANY},
    )
    stub.add_response("get_query_results", {"status": "Failed", "results": []}, {"queryId": "q-2"})
    stub.activate()

    # A failed run must exit non-zero so the CronJob shows as failed, rather
    # than publishing nothing and looking healthy.
    with pytest.raises(RuntimeError, match="Failed"):
        run(s3, logs, cloudwatch, settings(), now=NOW)


@pytest.mark.parametrize(
    "message, expected",
    [
        (scored_line({"claim_amount": 1.0}), True),
        (json.dumps({"log": scored_line({"claim_amount": 1.0}) + "\n", "kubernetes": {}}), True),
        ("2026-12-15T05:59:59Z stdout F " + scored_line({"claim_amount": 1.0}), True),
        (json.dumps({"event": "request_completed", "status": 200}), False),
        ("INFO request_id=abc model=nova status=success claim_scored", False),
        (json.dumps({"log": "not json"}), False),
    ],
)
def test_parse_event_shapes(message, expected):
    assert (parse_event(message) is not None) is expected
