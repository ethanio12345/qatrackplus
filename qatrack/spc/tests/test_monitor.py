"""Unit tests for Phase II monitoring (change spc-engine 3.5). Pure-numpy."""

import numpy as np

from qatrack.spc.engine.monitor import (
    CUSUM_H,
    CUSUM_K,
    EWMA_L,
    EWMA_LAMBDA,
    monitor_segment,
    nelson_rules,
)


def _in_control(n, centre=1.0, sigma=0.1, seed=31):
    return list(centre + np.random.default_rng(seed).normal(0, sigma, n))


class TestIChartBreach:
    def test_beyond_limits_point_is_action(self):
        """A point outside centre ± 2.66σ is a 3σ (action) breach."""
        values = _in_control(20, seed=32) + [1.0 + 0.5]  # 5σ excursion
        results = monitor_segment(values, centre=1.0, sigma=0.1)
        assert results[-1]["beyond_limits"]
        assert not any(r["beyond_limits"] for r in results[:-1])

    def test_in_control_series_stays_ok(self):
        values = _in_control(100, seed=33)
        results = monitor_segment(values, centre=1.0, sigma=0.1)
        assert not any(r["beyond_limits"] for r in results)

    def test_sigma_zero_any_deviation_breaches(self):
        results = monitor_segment([2.0, 2.0, 2.5], centre=2.0, sigma=0.0)
        assert results[0]["beyond_limits"] is False  # exactly on centre
        assert results[2]["beyond_limits"] is True


class TestEWMA:
    def test_sustained_small_shift_trips(self):
        """A 1σ step trips EWMA; detection comes from the recursion, not the
        I-chart (individual shifted points may occasionally breach 2.66σ by
        sampling, but the shift itself is a 1σ effect)."""
        pre = _in_control(20, seed=34)
        shifted = list(1.1 + np.random.default_rng(35).normal(0, 0.1, 40))
        results = monitor_segment(pre + shifted, centre=1.0, sigma=0.1)
        shifted_results = results[20:]
        assert any(r["ewma_breach"] for r in shifted_results)

    def test_in_control_no_ewma_breach(self):
        values = _in_control(100, seed=36)
        results = monitor_segment(values, centre=1.0, sigma=0.1)
        assert not any(r["ewma_breach"] for r in results)

    def test_constants_are_design_values(self):
        assert EWMA_LAMBDA == 0.2
        assert EWMA_L == 2.86

    def test_ewma_recursion(self):
        """Hand-checked recursion on a constant stream:
        z_t = 1 + 0.2·Σ0.8^k·0.2 → 1.1785 after 10 points, → 1.2 as t→∞."""
        results = monitor_segment([1.2] * 10, centre=1.0, sigma=0.1)
        assert abs(results[0]["ewma"] - (0.2 * 1.2 + 0.8 * 1.0)) < 1e-12
        assert abs(results[9]["ewma"] - (1.0 + 0.2 * (1.0 - 0.8**10))) < 1e-12


class TestCUSUM:
    def test_sustained_small_drift_trips_cusum(self):
        """A persistent 0.75σ drift accumulates to h=5 in ~15-20 points."""
        pre = _in_control(10, seed=37)
        drifted = list(1.075 + np.random.default_rng(38).normal(0, 0.1, 40))
        results = monitor_segment(pre + drifted, centre=1.0, sigma=0.1)
        assert any(r["cusum_breach"] for r in results)

    def test_single_spike_does_not_trip_cusum(self):
        """CUSUM ignores an isolated sub-h spike (z - k < h): that's the
        I-chart's job. A 4.5σ point accumulates 4.0 < 5.0."""
        values = _in_control(40, seed=39)
        values[20] += 0.45  # 4.5σ isolated excursion
        results = monitor_segment(values, centre=1.0, sigma=0.1)
        assert results[20]["beyond_limits"]  # the I-chart catches it
        assert not any(r["cusum_breach"] for r in results)

    def test_cusum_constants(self):
        assert CUSUM_K == 0.5
        assert CUSUM_H == 5.0

    def test_cusum_hand_computation(self):
        """Constant +1.0σ stream (binary-exact values): S⁺ grows by 0.5 per
        point and breaches h=5 at the 10th point, resetting after."""
        results = monitor_segment([1.0] * 10, centre=0.5, sigma=0.5)
        assert abs(results[0]["cusum_plus"] - 0.5) < 1e-12
        assert abs(results[8]["cusum_plus"] - 4.5) < 1e-12
        assert results[9]["cusum_breach"]  # 4.5 + 0.5 = 5.0 >= h
        assert results[9]["cusum_plus"] == 0.0  # reset after breach
        assert not results[8]["cusum_breach"]


class TestNelson:
    def test_rule1_beyond_three_sigma(self):
        flags = nelson_rules([0.0, 0.5, 4.0, 0.2])
        assert flags[2] == [1]

    def test_rule2_nine_same_side(self):
        z = [0.2] * 8 + [-0.3] + [0.2] * 9
        flags = nelson_rules(z)
        rule2_hits = [i for i, f in enumerate(flags) if 2 in f]
        assert rule2_hits == [17]  # 9th consecutive positive after the negative

    def test_rule3_six_increasing(self):
        """Six points steadily increasing = 5 transitions; fires at the 6th."""
        z = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0, 1.2, 1.0]
        flags = nelson_rules(z)
        assert 3 in flags[5]  # 6th consecutive increasing point
        assert 3 not in flags[6]  # the streak broke at index 6

    def test_rule4_alternating(self):
        z = [
            0.5,
            -0.4,
            0.6,
            -0.5,
            0.4,
            -0.6,
            0.5,
            -0.4,
            0.7,
            -0.5,
            0.4,
            -0.6,
            0.5,
            -0.4,
        ]
        flags = nelson_rules(z)
        assert 4 in flags[13]  # 14th alternating point
        assert all(4 not in f for f in flags[:13])

    def test_quiet_series_no_rules(self):
        flags = nelson_rules(list(np.random.default_rng(40).normal(0, 1, 60)))
        assert all(f == [] for f in flags)

    def test_rules_reported_per_point(self):
        values = _in_control(30, seed=41) + [1.5]
        results = monitor_segment(values, centre=1.0, sigma=0.1)
        assert 1 in results[-1]["nelson"]
        assert all(1 not in r["nelson"] for r in results[:-1])


class TestIncrementalState:
    def test_carried_state_equals_full_run(self):
        """Splitting the stream must reproduce the full-run state — the
        property the incremental driver (3.7) relies on."""
        values = _in_control(30, seed=42)
        full = monitor_segment(values, centre=1.0, sigma=0.1)
        first = monitor_segment(values[:10], centre=1.0, sigma=0.1)
        rest = monitor_segment(
            values[10:],
            centre=1.0,
            sigma=0.1,
            ewma_state=(first[-1]["ewma"],),
            cusum_state=(first[-1]["cusum_plus"], first[-1]["cusum_minus"]),
        )
        assert abs(rest[0]["ewma"] - full[10]["ewma"]) < 1e-12
        assert abs(rest[0]["cusum_plus"] - full[10]["cusum_plus"]) < 1e-12
        assert abs(rest[-1]["ewma"] - full[-1]["ewma"]) < 1e-12

    def test_nan_passthrough_keeps_state(self):
        results = monitor_segment([1.0, float("nan"), 1.05], centre=1.0, sigma=0.1)
        assert results[1]["value"] is None
        assert results[1]["ewma"] == results[0]["ewma"]
        assert results[2]["ewma"] > results[1]["ewma"]
