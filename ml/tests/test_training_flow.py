import json

import pandas as pd
from claim_schema import FEATURES, LABEL
from conftest import ROOT, STEPS, run_script


def test_splits_are_stratified_and_complete(pipeline_run):
    processed = pipeline_run["processed"]
    splits = {
        name: pd.read_csv(processed / name / f"{name}.csv")
        for name in ("train", "validation", "test")
    }

    assert sum(len(s) for s in splits.values()) == 12_000
    assert [list(s.columns) for s in splits.values()] == [[*FEATURES, LABEL]] * 3
    rates = [s[LABEL].mean() for s in splits.values()]
    assert max(rates) - min(rates) < 0.01


def test_baseline_covers_every_feature(pipeline_run):
    baseline = json.loads((pipeline_run["processed"] / "baseline" / "baseline.json").read_text())

    assert list(baseline["features"]) == FEATURES
    for name, entry in baseline["features"].items():
        assert len(entry["expected"]) == len(entry["bin_edges"]) + 1, name
        assert abs(sum(entry["expected"]) - 1) < 1e-9, name


def test_model_artifact_carries_its_serving_code(pipeline_run):
    model_dir = pipeline_run["model_dir"]
    assert (model_dir / "model.joblib").exists()
    assert (model_dir / "code" / "inference.py").exists()
    assert (model_dir / "code" / "claim_schema.py").exists()


def test_synthetic_model_clears_the_default_quality_gate(pipeline_run):
    report = json.loads(pipeline_run["evaluation"].read_text())
    # 0.75 is the pipeline's default MinAuc. If the data and model cannot clear
    # it locally, every pipeline run would end in the Fail step.
    assert report["metrics"]["auc"]["value"] >= 0.75


def test_preprocess_refuses_input_missing_a_feature(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    pd.DataFrame({"claim_amount": [100.0], LABEL: [0]}).to_csv(raw / "claims.csv", index=False)

    result = run_script(
        STEPS / "preprocess.py", "--input-dir", raw, "--output-dir", tmp_path / "out"
    )

    assert result.returncode != 0
    assert "missing columns" in result.stderr


def test_generator_is_deterministic(tmp_path):
    for name in ("a.csv", "b.csv"):
        run_script(ROOT / "data" / "generate.py", "--rows", 500, "--output", tmp_path / name)

    assert (tmp_path / "a.csv").read_bytes() == (tmp_path / "b.csv").read_bytes()
