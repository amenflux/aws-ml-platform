"""The serving handler, loaded from the model artefact the way the container does."""

import importlib.util
import json
import tarfile

import pytest


@pytest.fixture(scope="module")
def served(pipeline_run, tmp_path_factory):
    # Unpack model.tar.gz into a fresh directory, as the endpoint does into
    # /opt/ml/model, and import the handler from its code/ folder.
    model_dir = tmp_path_factory.mktemp("opt-ml-model")
    with tarfile.open(pipeline_run["model_archive"]) as tar:
        tar.extractall(model_dir, filter="data")

    spec = importlib.util.spec_from_file_location(
        "served_inference", model_dir / "code" / "inference.py"
    )
    handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler)
    return handler, handler.model_fn(str(model_dir))


def claim(**overrides):
    base = {
        "claim_amount": 1800.0,
        "policy_tenure_months": 48,
        "customer_age": 45,
        "prior_claims_3y": 0,
        "days_to_report": 1,
        "vehicle_age_years": 5,
        "incident_hour": 14,
        "has_police_report": 1,
        "channel_online": 0,
    }
    return {**base, **overrides}


def invoke(handler, model, body: dict, content_type="application/json", accept="application/json"):
    data = handler.input_fn(json.dumps(body).encode(), content_type)
    prediction = handler.predict_fn(data, model)
    payload, mime = handler.output_fn(prediction, accept)
    return json.loads(payload), mime


def test_round_trip_returns_one_probability_per_instance(served):
    handler, model = served
    body, mime = invoke(handler, model, {"instances": [claim(), claim(claim_amount=500.0)]})

    assert mime == "application/json"
    assert len(body["predictions"]) == 2
    for p in body["predictions"]:
        assert 0.0 <= p["needs_review_probability"] <= 1.0


def test_risky_claim_scores_higher_than_routine_claim(served):
    handler, model = served
    routine = claim()
    risky = claim(
        claim_amount=15000.0,
        prior_claims_3y=3,
        days_to_report=25,
        incident_hour=2,
        has_police_report=0,
        channel_online=1,
        policy_tenure_months=3,
    )

    body, _ = invoke(handler, model, {"instances": [routine, risky]})
    routine_p, risky_p = (p["needs_review_probability"] for p in body["predictions"])

    assert risky_p > routine_p


def test_missing_feature_is_rejected_not_defaulted(served):
    handler, _ = served
    incomplete = claim()
    del incomplete["days_to_report"]

    with pytest.raises(ValueError, match="days_to_report"):
        handler.input_fn(json.dumps({"instances": [incomplete]}), "application/json")


def test_only_json_is_accepted(served):
    handler, _ = served
    with pytest.raises(ValueError, match="unsupported content type"):
        handler.input_fn("1800,48,45,0,1,5,14,1,0", "text/csv")
