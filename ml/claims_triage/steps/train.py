"""Pipeline step 2: train the claims-triage classifier.

SageMaker training containers pass data and output locations through SM_*
environment variables and hyperparameters as command-line flags. Both are read
here with local fallbacks, so the same script trains on a laptop.
"""

import argparse
import os
import shutil
import sys
from pathlib import Path

import joblib
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

# Step scripts run as plain files. Inside a processing job claim_schema.py
# sits next to them; in the source tree and the training bundle it is one level
# up. Put whichever holds it on sys.path.
_HERE = Path(__file__).resolve().parent
BUNDLE_ROOT = next(p for p in (_HERE, _HERE.parent) if (p / "claim_schema.py").exists())
sys.path.insert(0, str(BUNDLE_ROOT))
from claim_schema import FEATURES, LABEL  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--learning_rate", type=float, default=0.1)
    parser.add_argument("--max_iter", type=int, default=200)
    parser.add_argument("--max_leaf_nodes", type=int, default=31)
    parser.add_argument(
        "--model-dir", type=Path, default=Path(os.environ.get("SM_MODEL_DIR", "model"))
    )
    parser.add_argument(
        "--train", type=Path, default=Path(os.environ.get("SM_CHANNEL_TRAIN", "data/train"))
    )
    parser.add_argument(
        "--validation",
        type=Path,
        default=Path(os.environ.get("SM_CHANNEL_VALIDATION", "data/validation")),
    )
    # SageMaker may append flags this script does not define; ignore them
    # rather than failing the job.
    args, _ = parser.parse_known_args()

    train = pd.read_csv(args.train / "train.csv")
    validation = pd.read_csv(args.validation / "validation.csv")

    model = HistGradientBoostingClassifier(
        learning_rate=args.learning_rate,
        max_iter=args.max_iter,
        max_leaf_nodes=args.max_leaf_nodes,
        random_state=42,
    )
    model.fit(train[FEATURES], train[LABEL])

    validation_auc = roc_auc_score(
        validation[LABEL], model.predict_proba(validation[FEATURES])[:, 1]
    )
    # Printed in a fixed format so a training-job metric definition can scrape
    # it into CloudWatch.
    print(f"validation_auc={validation_auc:.4f}")

    args.model_dir.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, args.model_dir / "model.joblib")

    # Ship the serving handler inside the model artifact. The registered model
    # then needs no repack step, and code and weights are versioned together.
    code_dir = args.model_dir / "code"
    code_dir.mkdir(exist_ok=True)
    shutil.copy(_HERE / "inference.py", code_dir / "inference.py")
    shutil.copy(BUNDLE_ROOT / "claim_schema.py", code_dir / "claim_schema.py")


if __name__ == "__main__":
    main()
