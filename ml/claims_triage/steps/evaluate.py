"""Pipeline step 3: score the held-out test split and write evaluation.json.

The report is read twice: by the pipeline's quality gate (metrics.auc.value)
and by the Model Registry, which shows it next to the model version a reviewer
is deciding whether to approve.
"""

import argparse
import json
import sys
import tarfile
from pathlib import Path

import joblib
import pandas as pd
from sklearn.metrics import accuracy_score, precision_score, recall_score, roc_auc_score

# Step scripts run as plain files. Inside a processing job claim_schema.py
# sits next to them; in the source tree and the training bundle it is one level
# up. Put whichever holds it on sys.path.
_HERE = Path(__file__).resolve().parent
BUNDLE_ROOT = next(p for p in (_HERE, _HERE.parent) if (p / "claim_schema.py").exists())
sys.path.insert(0, str(BUNDLE_ROOT))
from claim_schema import FEATURES, LABEL  # noqa: E402

BASE = Path("/opt/ml/processing")

# Threshold for the precision/recall figures in the report. The quality gate
# uses AUC, which does not depend on a threshold.
DECISION_THRESHOLD = 0.5


def load_model(model_dir: Path):
    archive = model_dir / "model.tar.gz"
    if archive.exists():
        with tarfile.open(archive) as tar:
            tar.extractall(model_dir, filter="data")
    return joblib.load(model_dir / "model.joblib")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", type=Path, default=BASE / "model")
    parser.add_argument("--test-dir", type=Path, default=BASE / "test")
    parser.add_argument("--output-dir", type=Path, default=BASE / "evaluation")
    args = parser.parse_args()

    model = load_model(args.model_dir)
    test = pd.read_csv(args.test_dir / "test.csv")

    probabilities = model.predict_proba(test[FEATURES])[:, 1]
    predictions = (probabilities >= DECISION_THRESHOLD).astype(int)

    report = {
        "metrics": {
            "auc": {"value": float(roc_auc_score(test[LABEL], probabilities))},
            "accuracy": {"value": float(accuracy_score(test[LABEL], predictions))},
            "precision": {
                "value": float(precision_score(test[LABEL], predictions, zero_division=0))
            },
            "recall": {"value": float(recall_score(test[LABEL], predictions, zero_division=0))},
            "test_rows": {"value": len(test)},
        }
    }

    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "evaluation.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
