"""Population Stability Index: how far a feature's live distribution has moved.

Shared by the preprocessing step, which writes the baseline from the training
split, and by the drift job, which compares live traffic against it. Both sides
must bin values identically or the comparison is meaningless, which is why the
binning lives here and nowhere else.

Rule of thumb for PSI: below 0.1 stable, 0.1-0.2 worth watching, above 0.2 the
population has shifted enough that the model's training data no longer
represents what it is scoring.
"""

import numpy as np

# An empty bin would make the log term infinite. Flooring proportions keeps a
# bin that is empty on one side contributing a large but finite amount.
EPSILON = 1e-4


def quantile_bin_edges(values, bins: int = 10) -> list[float]:
    """Interior cut points at the training data's quantiles.

    Only the interior edges are stored: the first bin is open to -inf and the
    last to +inf, so a live value outside the training range still lands in a
    bin instead of being dropped. Edges are observed values, not interpolated
    ones: interpolation would invent a 0.3 cut between the 0s and 1s of a flag.
    Duplicate quantiles (common for discrete features) collapse into one edge.
    """
    values = np.asarray(values, dtype=float)
    quantiles = np.linspace(0, 1, bins + 1)[1:-1]
    return [float(edge) for edge in np.unique(np.quantile(values, quantiles, method="lower"))]


def bin_proportions(values, edges: list[float]) -> list[float]:
    """Share of values in each bin; len(edges) + 1 bins, right-closed."""
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return [0.0] * (len(edges) + 1)
    indices = np.searchsorted(np.asarray(edges, dtype=float), values, side="left")
    counts = np.bincount(indices, minlength=len(edges) + 1)
    return [float(c) for c in counts / values.size]


def psi(expected: list[float], actual: list[float]) -> float:
    expected_arr = np.clip(np.asarray(expected, dtype=float), EPSILON, None)
    actual_arr = np.clip(np.asarray(actual, dtype=float), EPSILON, None)
    return float(np.sum((actual_arr - expected_arr) * np.log(actual_arr / expected_arr)))


def build_baseline(frame, features: list[str], bins: int = 10) -> dict:
    """Baseline document written next to the model and read by the drift job."""
    baseline = {"features": {}}
    for name in features:
        edges = quantile_bin_edges(frame[name], bins)
        baseline["features"][name] = {
            "bin_edges": edges,
            "expected": bin_proportions(frame[name], edges),
        }
    return baseline
