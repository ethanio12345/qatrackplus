"""Unit tests for Phase I baselines (change spc-engine 3.3 + 3.17 revision).

3.17 revised the sigma estimator: the segment sigma is the settling-window
standard deviation with plain three-sigma limits — the published I-MR
constants assume iid points and flooded the chart on autocorrelated MPC data
(26 % action rate). See baselines.py for the measured rationale.
"""

import numpy as np

from qatrack.spc.engine.baselines import (
    I_LIMIT_FACTOR,
    floor_for_tier,
    moving_ranges,
    phase_i_baseline,
)


class TestLimitConstants:
    """Pin the revised limit convention (plain three-sigma)."""

    def test_i_limit_factor_is_three(self):
        assert I_LIMIT_FACTOR == 3.0

    def test_limits_consistent_with_factor(self):
        values = list(1.0 + np.random.default_rng(1).normal(0, 0.1, 30))
        b = phase_i_baseline(values, tier="daily")
        assert abs(b["ucl"] - (b["centre"] + I_LIMIT_FACTOR * b["sigma_mr"])) < 1e-12
        assert abs(b["lcl"] - (b["centre"] - I_LIMIT_FACTOR * b["sigma_mr"])) < 1e-12

    def test_sigma_is_sample_std_of_clean_points(self):
        values = list(2.0 + np.random.default_rng(4).normal(0, 0.2, 40))
        b = phase_i_baseline(values, tier="daily")
        expected = float(np.std(values, ddof=1))
        assert abs(b["sigma_mr"] - expected) < 1e-12


class TestStatisticalRecovery:
    def test_sigma_recovered_from_normal_sample(self):
        """The estimator recovers σ within sampling noise (std is unbiased
        with ddof=1; over 5 replicates at n=200 the mean must sit within 10 %
        of the true 0.5)."""
        raws = []
        for seed in range(1, 6):
            values = np.random.default_rng(seed).normal(10.0, 0.5, 200)
            raws.append(float(np.std(values, ddof=1)))
        assert abs(float(np.mean(raws)) - 0.5) < 0.05
        b = phase_i_baseline(
            list(np.random.default_rng(2).normal(10.0, 0.5, 200)), tier="daily"
        )
        assert b["sufficient"]
        assert abs(b["centre"] - 10.0) < 0.05

    def test_limits_bracket_normal_data(self):
        rng = np.random.default_rng(7)
        values = list(rng.normal(0.0, 1.0, 100))
        b = phase_i_baseline(values, tier="daily")
        breaches = sum(1 for v in values if v > b["ucl"] or v < b["lcl"])
        assert breaches <= 2  # ~0.3% expected, allow sampling slack

    def test_autocorrelated_series_gets_honest_limits(self):
        """The 3.17 rationale in miniature: an AR(1) series (phi = 0.7) has a
        within-era spread ~2x its short-term (MR-based) sigma. The std-basis
        limits must bracket it at roughly the normal-theory rate, which the
        MR basis could not (it put ~15-25% of points 'beyond limits')."""
        rng = np.random.default_rng(11)
        phi, eps = 0.7, 0.05
        x = 0.0
        values = []
        for _ in range(300):
            x = phi * x + rng.normal(0, eps)
            values.append(x + 10.0)
        b = phase_i_baseline(values, tier="daily")
        breaches = sum(1 for v in values if v > b["ucl"] or v < b["lcl"])
        mr_sigma = float(np.mean(moving_ranges(values))) / 1.128
        assert b["sigma_mr"] > mr_sigma * 1.8  # std absorbs the autocorrelation
        assert breaches / len(values) < 0.05

    def test_textbook_worked_example(self):
        """A hand-checkable series — sigma is the plain sample std; limits
        sit three sigma either side of the MEDIAN centre."""
        values = [0.0, 0.2, -0.2, 0.1, -0.1, 0.15, -0.15, 0.05, -0.05, 0.1]
        expected_sigma = float(np.std(values, ddof=1))
        b = phase_i_baseline(values, tier="daily")
        assert abs(b["sigma_mr"] - expected_sigma) < 1e-12
        assert abs(b["ucl"] - (b["centre"] + 3.0 * expected_sigma)) < 1e-12
        assert b["sufficient"]  # n = 10 == daily floor

    def test_gross_contaminant_inflates_sigma(self):
        """No Nelson iteration any more: a gross contaminant raises sigma
        (robustness comes from the upstream Hampel filter, not the
        estimator). Centre (median) stays put."""
        rng = np.random.default_rng(3)
        clean = list(rng.normal(0.0, 0.1, 39))
        b_clean = phase_i_baseline(clean, tier="daily")
        b_cont = phase_i_baseline(clean + [5.0], tier="daily")
        assert b_cont["sigma_mr"] > b_clean["sigma_mr"]
        assert abs(b_cont["centre"] - b_clean["centre"]) < 0.005
        assert b_cont["excluded"] == []


class TestTierFloors:
    def test_floor_table(self):
        assert floor_for_tier("daily") == 10
        assert floor_for_tier("weekly") == 6
        assert floor_for_tier("monthly") == 5
        assert floor_for_tier("quarterly") == 4

    def test_below_floor_insufficient(self):
        values = [1.0, 1.1, 0.9, 1.05]  # fine as quarterly, short as daily
        assert phase_i_baseline(values, tier="quarterly")["sufficient"]
        daily = phase_i_baseline(values, tier="daily")
        assert not daily["sufficient"]
        assert daily["centre"] is not None and daily["sigma_mr"] is not None

    def test_single_point(self):
        b = phase_i_baseline([2.5])
        assert b["centre"] == 2.5
        assert b["sigma_mr"] is None
        assert not b["sufficient"]

    def test_empty(self):
        b = phase_i_baseline([])
        assert b["centre"] is None and b["sigma_mr"] is None

    def test_nan_values_ignored(self):
        values = [1.0, float("nan"), 1.1, 0.9, float("nan"), 1.05, 0.95, 1.0]
        b = phase_i_baseline(values, tier="quarterly")
        assert b["n_points"] == 6
        assert b["sufficient"]

    def test_constant_series_zero_sigma(self):
        b = phase_i_baseline([2.0] * 12, tier="daily")
        assert b["sigma_mr"] == 0.0
        assert b["ucl"] == b["centre"] == b["lcl"]


class TestSettleWindow:
    def test_sigma_estimated_over_first_settle_points_only(self):
        """Freeze semantics: sigma comes from the FIRST 60 clean points even
        when the segment is much longer (design D10)."""
        rng = np.random.default_rng(21)
        quiet = list(rng.normal(5.0, 0.05, 60))
        wild = list(rng.normal(5.0, 0.5, 140))
        b = phase_i_baseline(quiet + wild, tier="daily", settle=60)
        assert abs(b["sigma_mr"] - float(np.std(quiet, ddof=1))) < 1e-12
        assert b["settled"] is True

    def test_unsettled_segment_estimates_over_all_points(self):
        rng = np.random.default_rng(22)
        values = list(rng.normal(5.0, 0.2, 40))
        b = phase_i_baseline(values, tier="daily", settle=60)
        assert abs(b["sigma_mr"] - float(np.std(values, ddof=1))) < 1e-12
        assert b["settled"] is False
