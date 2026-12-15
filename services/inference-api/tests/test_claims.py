import io
import json
import logging

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from app import claims
from tests.conftest import metric

CLAIM = {
    "claim_amount": 18450.0,
    "policy_tenure_months": 4,
    "customer_age": 23,
    "prior_claims_3y": 2,
    "days_to_report": 19,
    "vehicle_age_years": 11,
    "incident_hour": 2,
    "has_police_report": False,
    "channel_online": True,
}


@pytest.fixture
def endpoint(monkeypatch):
    """The real sagemaker-runtime client, stubbed at the wire."""
    client = boto3.client("sagemaker-runtime", region_name="eu-central-1")
    monkeypatch.setattr(claims, "_runtime", client)
    with Stubber(client) as stubber:
        yield stubber


@pytest.fixture
def inference_records():
    """Capture the JSON lines the drift job will later read."""
    records: list[dict] = []

    class Collector(logging.Handler):
        def emit(self, record):
            records.append(json.loads(record.getMessage()))

    handler = Collector()
    claims.inference_log.addHandler(handler)
    yield records
    claims.inference_log.removeHandler(handler)


def stub_prediction(stubber, probability: float):
    body = json.dumps({"predictions": [{"needs_review_probability": probability}]}).encode()
    expected_features = {**CLAIM, "has_police_report": 0, "channel_online": 1}
    stubber.add_response(
        "invoke_endpoint",
        {"Body": StreamingBody(io.BytesIO(body), len(body)), "ContentType": "application/json"},
        {
            "EndpointName": "claims-triage",
            "ContentType": "application/json",
            "Accept": "application/json",
            "Body": json.dumps({"instances": [expected_features]}),
        },
    )


def test_high_risk_claim_goes_to_specialist_review_and_is_logged_for_drift(
    client, endpoint, inference_records
):
    stub_prediction(endpoint, 0.87)
    routed_before = metric("claims_routed_total", route="specialist_review")

    response = client.post("/claims/score", json=CLAIM)

    body = response.json()
    assert response.status_code == 200
    assert body["route"] == "specialist_review"
    assert body["needs_review_probability"] == 0.87
    assert metric("claims_routed_total", route="specialist_review") == routed_before + 1

    [record] = inference_records
    assert record["event"] == "claim_scored"
    assert record["features"]["channel_online"] == 1
    assert record["needs_review_probability"] == 0.87


def test_low_risk_claim_is_fast_tracked(client, endpoint, inference_records):
    stub_prediction(endpoint, 0.12)

    assert client.post("/claims/score", json=CLAIM).json()["route"] == "fast_track"


def test_invalid_claim_is_rejected_before_reaching_the_endpoint(client, endpoint):
    # No stubbed response: any call to the endpoint would fail the test.
    response = client.post("/claims/score", json={**CLAIM, "incident_hour": 31})

    assert response.status_code == 422


def test_endpoint_failure_returns_502_and_is_counted(client, endpoint):
    endpoint.add_client_error(
        "invoke_endpoint", service_error_code="ModelError", http_status_code=424
    )
    errors_before = metric("claims_scoring_errors_total", error_type="ModelError")

    response = client.post("/claims/score", json=CLAIM)

    assert response.status_code == 502
    assert metric("claims_scoring_errors_total", error_type="ModelError") == errors_before + 1


def test_scoring_is_unavailable_when_no_endpoint_is_configured(client, monkeypatch):
    monkeypatch.setattr(claims, "ENDPOINT_NAME", "")

    assert client.post("/claims/score", json=CLAIM).status_code == 503
