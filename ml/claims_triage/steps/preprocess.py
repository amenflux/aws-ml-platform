"""Pipeline step 1: split the raw claims data and write the drift baseline.

Runs inside a SageMaker Processing job, where inputs and outputs are plain
directories that SageMaker syncs with S3. The defaults are those container
paths; tests pass temporary directories instead.
"""

import argparse
import json
import sys
from pathlib import Path

import pandas as pd
from sklearn.model_selection import train_test_split

# Step scripts run as plain files. Inside a processing job claim_schema.py
# sits next to them; in the source tree and the training bundle it is one level
# up. Put whichever holds it on sys.path.
_HERE = Path(__file__).resolve().parent
BUNDLE_ROOT = next(p for p in (_HERE, _HERE.parent) if (p / "claim_schema.py").exists())
sys.path.insert(0, str(BUNDLE_ROOT))
from claim_schema import FEATURES, LABEL  # noqa: E402
from population_stability import build_baseline  # noqa: E402

BASE = Path("/opt/ml/processing")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", type=Path, default=BASE / "input")
    parser.add_argument("--output-dir", type=Path, default=BASE)
    parser.add_argument("--test-size", type=float, default=0.15)
    parser.add_argument("--validation-size", type=float, default=0.15)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    files = sorted(args.input_dir.glob("*.csv"))
    if not files:
        sys.exit(f"no CSV files found in {args.input_dir}")
    frame = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)

    missing = set([*FEATURES, LABEL]) - set(frame.columns)
    if missing:
        sys.exit(f"input is missing columns: {sorted(missing)}")
    frame = frame[[*FEATURES, LABEL]].dropna()

    # Stratified so the rarer positive class has the same share in every split;
    # otherwise test AUC moves with the luck of the split.
    train, holdout = train_test_split(
        frame,
        test_size=args.test_size + args.validation_size,
        stratify=frame[LABEL],
        random_state=args.seed,
    )
    validation, test = train_test_split(
        holdout,
        test_size=args.test_size / (args.test_size + args.validation_size),
        stratify=holdout[LABEL],
        random_state=args.seed,
    )

    for name, split in (("train", train), ("validation", validation), ("test", test)):
        out = args.output_dir / name
        out.mkdir(parents=True, exist_ok=True)
        split.to_csv(out / f"{name}.csv", index=False)

    # The baseline describes what the model was trained on. It is computed
    # from the training split only: validation and test rows were never seen
    # by the model, so they are not part of "normal" for it.
    baseline_dir = args.output_dir / "baseline"
    baseline_dir.mkdir(parents=True, exist_ok=True)
    (baseline_dir / "baseline.json").write_text(
        json.dumps(build_baseline(train, FEATURES), indent=2)
    )

    print(
        f"rows={len(frame)} train={len(train)} validation={len(validation)} test={len(test)} "
        f"positive_rate={frame[LABEL].mean():.3f}"
    )


if __name__ == "__main__":
    main()
