"""Unit tests for segmentation (change spc-engine 3.2). Pure-numpy."""

import numpy as np

from qatrack.spc.engine.segments import min_size_for_tier, segment_points


def _two_level_series(n_per=40, levels=(1.0, 2.0), sigma=0.05, seed=11):
    rng = np.random.default_rng(seed)
    return np.concatenate([lvl + rng.normal(0, sigma, n_per) for lvl in levels])


class TestMinSize:
    def test_tier_table(self):
        assert min_size_for_tier("daily") == 10
        assert min_size_for_tier("weekly") == 6
        assert min_size_for_tier("monthly") == 5
        assert min_size_for_tier("quarterly") == 4

    def test_unknown_tier_falls_back(self):
        assert min_size_for_tier("nonsense") == 10


class TestPELTSegmentation:
    def test_step_found_within_one_point(self):
        """A synthetic step yields a boundary within ±1 point of the truth."""
        values = _two_level_series(n_per=40, seed=11)
        bounds = segment_points(values, tier="daily")
        assert len(bounds) >= 2
        detected = min(bounds[1:], key=lambda b: abs(b - 40))
        assert abs(detected - 40) <= 1

    def test_flat_series_has_no_interior_boundary(self):
        rng = np.random.default_rng(4)
        values = 1.0 + rng.normal(0, 0.05, 80)
        bounds = segment_points(values, tier="daily")
        assert bounds == [0]

    def test_min_size_suppresses_micro_segments(self):
        """Two 5-point excursions on a daily series (min_size 10) are not
        proposed as segments."""
        values = _two_level_series(n_per=40, seed=11)
        values[50:55] = 5.0  # 5-point spike: below daily min_size on both sides
        bounds = segment_points(values, tier="daily")
        interior = [b for b in bounds if b != 0]
        assert not any(abs(b - 50) <= 6 for b in interior)

    def test_short_series_no_segments(self):
        """Below 2*min_size there is nothing to segment."""
        values = _two_level_series(n_per=8)  # 16 points < 2*10
        assert segment_points(values, tier="daily") == [0]
        # the same 16 points as a monthly series (min_size 5) may segment
        assert isinstance(segment_points(values, tier="monthly"), list)

    def test_empty(self):
        assert segment_points(np.array([])) == []


class TestEventBoundaries:
    def test_event_boundary_always_a_boundary(self):
        """Event-known boundaries are hard constraints, never dropped."""
        values = _two_level_series(n_per=40, seed=12)  # statistical step at 40
        bounds = segment_points(values, tier="daily", event_boundaries=[25])
        assert 0 in bounds and 25 in bounds
        assert any(abs(b - 40) <= 1 for b in bounds)

    def test_pelt_runs_within_event_stretches(self):
        """A step inside the second event stretch is still found."""
        rng = np.random.default_rng(6)
        values = np.concatenate(
            [
                1.0 + rng.normal(0, 0.05, 30),
                2.0 + rng.normal(0, 0.05, 30),
                3.0 + rng.normal(0, 0.05, 30),
            ]
        )
        bounds = segment_points(values, tier="daily", event_boundaries=[30])
        assert bounds[0] == 0 and 30 in bounds
        assert any(abs(b - 60) <= 1 for b in bounds)  # step inside the stretch

    def test_boundaries_at_extremes_ignored(self):
        values = _two_level_series(seed=13)
        bounds = segment_points(
            values, tier="daily", event_boundaries=[0, len(values), -3]
        )
        assert bounds[0] == 0

    def test_multiple_events(self):
        values = _two_level_series(n_per=30, seed=14)
        bounds = segment_points(values, tier="daily", event_boundaries=[15, 45])
        assert bounds == sorted(set(bounds))
        for b in (15, 45):
            assert b in bounds
