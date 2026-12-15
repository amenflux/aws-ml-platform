"""Training/serving contract for the claims-triage model.

The API validates requests with ClaimFeatures; the model was trained on the
columns in claim_schema.FEATURES. If the two ever differ, requests still
validate and the endpoint still answers, but the model scores a column layout
it was never trained on. Nothing fails, the predictions are just wrong. This
test is the only thing that catches that, so it runs on every pull request.

Parsed with ast rather than imported: the two sides have different runtime
dependencies, and this check needs neither.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def api_fields() -> list[str]:
    tree = ast.parse((ROOT / "services/inference-api/app/claims.py").read_text())
    model = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ClaimFeatures"
    )
    return [
        statement.target.id
        for statement in model.body
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name)
    ]


def training_features() -> list[str]:
    tree = ast.parse((ROOT / "ml/claims_triage/claim_schema.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "FEATURES":
            return ast.literal_eval(node.value)
    raise AssertionError("FEATURES not found in claim_schema.py")


def test_api_accepts_exactly_the_features_the_model_was_trained_on_in_the_same_order():
    assert api_fields() == training_features()
