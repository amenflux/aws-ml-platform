"""Generate a synthetic motor-claims dataset with a learnable review signal.

Real claims data is personal data and cannot live in a public repository. A
seeded generator gives the pipeline something realistic to train on, and the
same seed always yields the same file, so a change in model quality points at
the code rather than at the data.

    python data/generate.py --rows 20000 --output claims.csv
"""

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from claim_schema import FEATURES, LABEL


def generate(rows: int, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)

    # Skewed distributions on purpose: claim values and reporting delays have
    # long tails in practice, and quantile binning in the drift baseline has to
    # cope with that.
    claim_amount = np.round(rng.lognormal(mean=7.5, sigma=0.9, size=rows), 2)
    policy_tenure_months = np.clip(rng.gamma(shape=2.0, scale=24.0, size=rows), 1, 360).astype(int)
    customer_age = np.clip(rng.normal(45, 14, size=rows), 18, 90).astype(int)
    prior_claims_3y = rng.poisson(0.4, size=rows)
    days_to_report = rng.geometric(p=0.25, size=rows) - 1
    vehicle_age_years = np.clip(rng.gamma(shape=2.0, scale=3.5, size=rows), 0, 25).astype(int)
    hour_weights = np.array(
        [1, 1, 1, 1, 1, 2, 4, 6, 7, 6, 5, 5, 6, 6, 5, 5, 6, 7, 7, 6, 4, 3, 2, 1], float
    )
    incident_hour = rng.choice(24, size=rows, p=hour_weights / hour_weights.sum())
    has_police_report = rng.binomial(1, 0.35, size=rows)
    channel_online = rng.binomial(1, 0.6, size=rows)

    # The review signal is a logistic function of the features plus noise, so
    # a model can learn it but never perfectly.
    logit = (
        -2.2
        + 1.3 * np.log(claim_amount / 2000)
        + 0.8 * prior_claims_3y
        + 0.15 * np.minimum(days_to_report, 30)
        - 0.010 * policy_tenure_months
        + 1.2 * (incident_hour < 5)
        - 1.4 * has_police_report
        + 0.4 * channel_online
        + 0.06 * np.maximum(vehicle_age_years - 10, 0)
        + rng.normal(0, 0.3, size=rows)
    )
    needs_review = rng.binomial(1, 1 / (1 + np.exp(-logit)))

    frame = pd.DataFrame(
        {
            "claim_amount": claim_amount,
            "policy_tenure_months": policy_tenure_months,
            "customer_age": customer_age,
            "prior_claims_3y": prior_claims_3y,
            "days_to_report": days_to_report,
            "vehicle_age_years": vehicle_age_years,
            "incident_hour": incident_hour,
            "has_police_report": has_police_report,
            "channel_online": channel_online,
            LABEL: needs_review,
        }
    )
    return frame[[*FEATURES, LABEL]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=20_000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", type=Path, default=Path("claims.csv"))
    args = parser.parse_args()

    frame = generate(args.rows, args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(args.output, index=False)
    print(f"wrote {len(frame)} rows to {args.output} (positive rate {frame[LABEL].mean():.3f})")


if __name__ == "__main__":
    main()
