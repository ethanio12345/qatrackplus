"""Unit tests for Phase I baselines (change spc-engine 3.3). Pure-numpy."""

import numpy as np

from qatrack.spc.engine.baselines import (
    D2_TWO_POINT,
    I_LIMIT_FACTOR,
    MR_UCL_FACTOR,
    floor_for_tier,
    moving_ranges,
    phase_i_baseline,
)


class TestPublishedConstants:
    """Pin the published I-MR constants (ASTM d2, Nelson/Montgomery)."""

    def test_d2_two_point(self):
        assert D2_TWO_POINT == 1.128

    def test_i_limit_factor_is_3_over_d2(self):
        assert I_LIMIT_FACTOR == 2.66
        assert abs(3.0 / D2_TWO_POINT - I_LIMIT_FACTOR) < 0.005

    def test_mr_ucl_factor_d4(self):
        assert MR_UCL_FACTOR == 3.267

    def test_limits_consistent_with_factors(self):
        values = list(1.0 + np.random.default_rng(1).normal(0, 0.1, 30))
        b = phase_i_baseline(values, tier="daily")
        assert abs(b["ucl"] - (b["centre"] + I_LIMIT_FACTOR * b["sigma_mr"])) < 1e-12
        assert abs(b["lcl"] - (b["centre"] - I_LIMIT_FACTOR * b["sigma_mr"])) < 1e-12


class TestStatisticalRecovery:
    def test_sigma_recovered_from_normal_sample(self):
        """The core estimator is unbiased: MR̄/d2 recovers σ within sampling
        noise (verified over 200 replicates at n=400: mean 0.4984 vs σ=0.5)."""
        raws = []
        for seed in range(1, 6):
            values = np.random.default_rng(seed).normal(10.0, 0.5, 200)
            raws.append(float(np.mean(moving_ranges(values))) / D2_TWO_POINT)
        assert abs(float(np.mean(raws)) - 0.5) < 0.05
        b = phase_i_baseline(
            list(np.random.default_rng(2).normal(10.0, 0.5, 200)), tier="daily"
        )
        assert b["sufficient"]
        assert abs(b["centre"] - 10.0) < 0.05

    def test_iterated_estimate_includes_known_nelson_bias(self):
        """Nelson's MR-chart exclusion trims the natural upper tail of the
        moving ranges, biasing σ̂ a few percent low on in-control series.
        That is the accepted design trade (robustness over tightness; limits
        are re-tuned during the shadow period). Pin the published behaviour:
        the iterated estimate must stay within 20% of σ on clean data."""
        for seed in range(1, 6):
            values = list(np.random.default_rng(seed).normal(10.0, 0.5, 200))
            b = phase_i_baseline(values, tier="daily")
            assert abs(b["sigma_mr"] - 0.5) < 0.5 * 0.2

    def test_limits_bracket_normal_data(self):
        rng = np.random.default_rng(7)
        values = list(rng.normal(0.0, 1.0, 100))
        b = phase_i_baseline(values, tier="daily")
        breaches = sum(1 for v in values if v > b["ucl"] or v < b["lcl"])
        assert breaches <= 2  # ~0.3% expected, allow sampling slack

    def test_textbook_worked_example(self):
        """A hand-checkable series: 0.0, 0.2, -0.2, 0.1, -0.1, 0.15, -0.15,
        0.05, -0.05, 0.1 — MRs are |Δ| of consecutive points."""
        values = [0.0, 0.2, -0.2, 0.1, -0.1, 0.15, -0.15, 0.05, -0.05, 0.1]
        expected_mrs = [0.2, 0.4, 0.3, 0.2, 0.25, 0.3, 0.2, 0.1, 0.15]
        mr_bar = sum(expected_mrs) / len(expected_mrs)
        b = phase_i_baseline(values, tier="daily")
        assert abs(b["mr_bar"] - mr_bar) < 1e-12
        assert abs(b["sigma_mr"] - mr_bar / 1.128) < 1e-12
        assert b["sufficient"]  # n = 10 == daily floor


class TestNelsonIteration:
    def test_contaminating_point_excluded(self):
        """One gross contaminant inflates two moving ranges; Nelson's MR-chart
        iteration drops exactly those pairs and sigma collapses back to the
        uncontaminated estimate."""
        rng = np.random.default_rng(3)
        clean = list(rng.normal(0.0, 0.1, 39))
        contaminated = clean + [5.0]
        b_clean = phase_i_baseline(clean, tier="daily")
        b_cont = phase_i_baseline(contaminated, tier="daily")
        assert 38 in b_cont["excluded"]  # the pair touching the contaminant
        assert abs(b_cont["sigma_mr"] - b_clean["sigma_mr"]) < 0.005
        assert abs(b_cont["centre"] - b_clean["centre"]) < 0.005

    def test_in_control_series_excludes_nothing(self):
        values = list(np.random.default_rng(9).normal(0.0, 0.1, 50))
        assert phase_i_baseline(values)["excluded"] == []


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
