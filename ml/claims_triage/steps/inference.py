"""Serving handler for the SageMaker scikit-learn container.

The container calls these four functions in order for every request:
model_fn once at start-up, then input_fn -> predict_fn -> output_fn.

Request  (application/json): {"instances": [{"claim_amount": 1200.0, ...}, ...]}
Response (application/json): {"predictions": [{"needs_review_probability": 0.12}, ...]}
"""

import json
import sys
from pathlib import Path

import joblib
import pandas as pd

# In the model artifact this file sits next to claim_schema.py (code/); in the
# source tree it is one level up. Look in both.
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in (_HERE, _HERE.parent) if (p / "claim_schema.py").exists())))
from claim_schema import FEATURES  # noqa: E402

JSON = "application/json"


def model_fn(model_dir):
    return joblib.load(Path(model_dir) / "model.joblib")


def input_fn(request_body, request_content_type):
    if request_content_type != JSON:
        raise ValueError(f"unsupported content type {request_content_type!r}; send {JSON}")
    if isinstance(request_body, (bytes, bytearray)):
        request_body = request_body.decode("utf-8")

    instances = json.loads(request_body).get("instances")
    if not isinstance(instances, list) or not instances:
        raise ValueError('body must be {"instances": [ {feature: value, ...}, ... ]}')

    # Fail loudly on a missing feature. Filling a default would return a
    # confident-looking score computed from data the caller never sent.
    for position, instance in enumerate(instances):
        missing = [f for f in FEATURES if f not in instance]
        if missing:
            raise ValueError(f"instance {position} is missing features: {missing}")

    # A DataFrame with named columns, in training order, so the model sees
    # exactly the layout it was fitted on.
    return pd.DataFrame(
        [{f: instance[f] for f in FEATURES} for instance in instances], columns=FEATURES
    )


def predict_fn(input_data, model):
    return model.predict_proba(input_data)[:, 1]


def output_fn(prediction, accept):
    if accept not in (JSON, "*/*", None):
        raise ValueError(f"unsupported accept type {accept!r}; use {JSON}")
    body = {"predictions": [{"needs_review_probability": round(float(p), 6)} for p in prediction]}
    return json.dumps(body), JSON
