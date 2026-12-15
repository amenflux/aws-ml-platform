"""Claims triage: score a claim with the model served by SageMaker.

The model is trained and registered by the pipeline in ml/claims_triage and
served from a SageMaker serverless endpoint. Requests go through this API
rather than to the endpoint directly, which gives one place to:

  * validate the request against the feature schema the model was trained on
  * record latency and prediction metrics in Prometheus
  * emit the inference log that the drift job reads. Serverless endpoints
    cannot capture their own traffic, so without this log there would be
    nothing to compare against the training baseline.
"""

import json
import logging
import os
import sys

from pydantic import BaseModel, Field

ENDPOINT_NAME = os.getenv("CLAIMS_ENDPOINT_NAME", "")

# Probability above which a claim goes to a specialist instead of the fast
# track. A business threshold, not a model property, so it is configuration.
REVIEW_THRESHOLD = float(os.getenv("CLAIMS_REVIEW_THRESHOLD", "0.5"))


class ClaimFeatures(BaseModel):
    """The model's input. Field order and names must match the training schema
    in ml/claims_triage/claim_schema.py; a contract test enforces it."""

    claim_amount: float = Field(gt=0, description="Claimed amount in EUR")
    policy_tenure_months: int = Field(ge=0)
    customer_age: int = Field(ge=18, le=110)
    prior_claims_3y: int = Field(ge=0)
    days_to_report: int = Field(ge=0)
    vehicle_age_years: int = Field(ge=0)
    incident_hour: int = Field(ge=0, le=23)
    has_police_report: bool
    channel_online: bool

    def as_model_input(self) -> dict:
        # The model was trained on 0/1 columns, not booleans.
        return {k: int(v) if isinstance(v, bool) else v for k, v in self.model_dump().items()}


# A dedicated logger that writes bare JSON lines to stdout. One JSON object per
# line is what CloudWatch Logs Insights parses without a custom pattern.
inference_log = logging.getLogger("claims.inference")
inference_log.propagate = False
if not inference_log.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    inference_log.addHandler(_handler)
    inference_log.setLevel(logging.INFO)

_runtime = None


def _sagemaker_runtime():
    # Created on first use so the service starts, and serves the LLM routes,
    # in environments where no endpoint exists.
    global _runtime
    if _runtime is None:
        import boto3
        from botocore.config import Config

        # A serverless endpoint that has scaled to zero takes seconds to cold
        # start, so the read timeout is generous.
        _runtime = boto3.client(
            "sagemaker-runtime",
            config=Config(retries={"mode": "standard", "max_attempts": 3}, read_timeout=60),
        )
    return _runtime


def is_configured() -> bool:
    return bool(ENDPOINT_NAME)


def score(features: ClaimFeatures) -> float:
    """Probability that the claim needs specialist review."""
    response = _sagemaker_runtime().invoke_endpoint(
        EndpointName=ENDPOINT_NAME,
        ContentType="application/json",
        Accept="application/json",
        Body=json.dumps({"instances": [features.as_model_input()]}),
    )
    body = json.loads(response["Body"].read())
    return float(body["predictions"][0]["needs_review_probability"])


def route_for(probability: float) -> str:
    return "specialist_review" if probability >= REVIEW_THRESHOLD else "fast_track"


def log_inference(request_id: str, features: ClaimFeatures, probability: float) -> None:
    inference_log.info(
        json.dumps(
            {
                "event": "claim_scored",
                "request_id": request_id,
                "endpoint": ENDPOINT_NAME,
                "features": features.as_model_input(),
                "needs_review_probability": probability,
            }
        )
    )
