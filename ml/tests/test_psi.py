import numpy as np
from population_stability import bin_proportions, psi, quantile_bin_edges

rng = np.random.default_rng(7)


def test_same_distribution_is_stable():
    training = rng.lognormal(7.5, 0.9, 20_000)
    live = rng.lognormal(7.5, 0.9, 20_000)

    edges = quantile_bin_edges(training)
    value = psi(bin_proportions(training, edges), bin_proportions(live, edges))

    assert value < 0.02


def test_shifted_distribution_crosses_the_alert_threshold():
    training = rng.lognormal(7.5, 0.9, 20_000)
    live = rng.lognormal(8.1, 0.9, 20_000)  # claims ~80% larger

    edges = quantile_bin_edges(training)
    value = psi(bin_proportions(training, edges), bin_proportions(live, edges))

    assert value > 0.2


def test_values_beyond_the_training_range_still_count():
    edges = quantile_bin_edges(np.arange(100))
    proportions = bin_proportions([-1_000, 50, 10_000], edges)

    assert abs(sum(proportions) - 1) < 1e-9
    assert proportions[0] > 0 and proportions[-1] > 0


def test_binary_feature_collapses_to_distinct_edges():
    flags = np.array([0] * 70 + [1] * 30)
    edges = quantile_bin_edges(flags)

    assert edges == [0.0, 1.0]
    assert bin_proportions(flags, edges) == [0.7, 0.3, 0.0]


def test_empty_bins_give_a_finite_psi():
    assert np.isfinite(psi([0.5, 0.5, 0.0], [0.0, 0.5, 0.5]))
