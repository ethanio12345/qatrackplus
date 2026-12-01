"""Unit tests for the provisional baseline (change spc-engine 3.4). Pure-numpy."""

import numpy as np

from qatrack.spc.engine.provisional import baseline_after_boundary, reestimate_count


def _in_control(n, centre=1.0, sigma=0.1, seed=17):
    return list(centre + np.random.default_rng(seed).normal(0, sigma, n))


class TestReestimateCounts:
    def test_table(self):
        assert reestimate_count("daily") == 5
        assert reestimate_count("weekly") == 3
        assert reestimate_count("monthly") == 3
        assert reestimate_count("quarterly") == 2


class TestProvisional:
    def test_monitoring_resumes_on_first_post_boundary_point(self):
        """The core guarantee: with a predecessor, even ONE post-boundary
        point has a usable (provisional) baseline — no blackout."""
        result = baseline_after_boundary(
            [1.02],
            tier="daily",
            previous_centre=1.0,
            previous_sigma=0.1,
        )
        assert result["mode"] == "provisional"
        assert result["centre"] == 1.0  # carried pre-boundary centre
        assert result["sigma_mr"] == 0.1  # inherited sigma

    def test_sigma_inherited_not_reestimated(self):
        """The inherited sigma must be the predecessor's, not the few new
        points' own (a 2-point sigma is noise)."""
        result = baseline_after_boundary(
            [1.5, 1.7],
            tier="daily",
            previous_centre=1.0,
            previous_sigma=0.05,
        )
        assert result["mode"] == "provisional"
        assert result["sigma_mr"] == 0.05

    def test_reestimation_at_tier_count(self):
        """After the tier re-estimation count the centre comes from the new
        segment's own data; sigma still inherited until the full floor."""
        values = _in_control(5, centre=2.0, seed=21)  # daily: 5 == reestimate count
        result = baseline_after_boundary(
            values, tier="daily", previous_centre=1.0, previous_sigma=0.1
        )
        assert result["mode"] == "reestimated"
        assert abs(result["centre"] - 2.0) < 0.05  # own centre, not carried 1.0
        assert result["sigma_mr"] == 0.1  # sigma still inherited

    def test_full_phase_i_at_floor(self):
        """At the tier floor the segment stands on its own Phase I baseline."""
        values = _in_control(15, centre=3.0, sigma=0.2, seed=22)
        result = baseline_after_boundary(
            values, tier="daily", previous_centre=1.0, previous_sigma=0.05
        )
        assert result["mode"] == "full"
        assert abs(result["centre"] - 3.0) < 0.1  # 15-point median sampling noise
        assert abs(result["sigma_mr"] - 0.2) < 0.06

    def test_tier_counts_differ(self):
        """Quarterly re-estimates from 2 points, weekly from 3."""
        q = baseline_after_boundary(
            [2.0, 2.1], tier="quarterly", previous_centre=1.0, previous_sigma=0.1
        )
        assert q["mode"] == "reestimated"
        w = baseline_after_boundary(
            [2.0, 2.1], tier="weekly", previous_centre=1.0, previous_sigma=0.1
        )
        assert w["mode"] == "provisional"
        w3 = baseline_after_boundary(
            [2.0, 2.1, 2.05], tier="weekly", previous_centre=1.0, previous_sigma=0.1
        )
        assert w3["mode"] == "reestimated"

    def test_provisional_marker_clears_at_reestimate_not_floor(self):
        """The provisional flag clears at the re-estimation count (5 daily),
        NOT at the full Phase I floor (10) — monitoring is properly centred
        long before full limits exist."""
        four = baseline_after_boundary(
            _in_control(4, seed=23),
            tier="daily",
            previous_centre=1.0,
            previous_sigma=0.1,
        )
        assert four["mode"] == "provisional"
        five = baseline_after_boundary(
            _in_control(5, seed=23),
            tier="daily",
            previous_centre=1.0,
            previous_sigma=0.1,
        )
        assert five["mode"] != "provisional"


class TestNoPredecessor:
    def test_insufficient_without_predecessor(self):
        result = baseline_after_boundary(_in_control(4, seed=24), tier="daily")
        assert result["mode"] == "insufficient"
        assert result["centre"] is None and result["sigma_mr"] is None

    def test_full_once_floor_met_without_predecessor(self):
        result = baseline_after_boundary(_in_control(10, seed=25), tier="daily")
        assert result["mode"] == "full"
        assert result["centre"] is not None and result["sigma_mr"] > 0

    def test_empty_segment(self):
        result = baseline_after_boundary(
            [], tier="daily", previous_centre=1.0, previous_sigma=0.1
        )
        assert result["mode"] == "provisional"  # zero points: carried forward
        assert result["n_points"] == 0
