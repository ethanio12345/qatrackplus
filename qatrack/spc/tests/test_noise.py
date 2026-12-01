"""Unit tests for noise-change detection (change spc-engine 3.6). Pure-numpy."""

import numpy as np

from qatrack.spc.engine.noise import (
    is_noise_change,
    noise_change_ratio,
    noise_changes,
    segment_sigmas,
)


class TestRatio:
    def test_basic_ratio(self):
        assert noise_change_ratio(0.1, 0.2) == 2.0
        assert noise_change_ratio(0.2, 0.1) == 0.5

    def test_degenerate_sigmas(self):
        assert noise_change_ratio(0.0, 0.1) is None
        assert noise_change_ratio(0.1, None) is None


class TestFlag:
    def test_increase_beyond_half_flagged(self):
        assert is_noise_change(0.1, 0.16)
        assert is_noise_change(0.1, 0.2)

    def test_decrease_beyond_half_flagged(self):
        assert is_noise_change(0.2, 0.09)
        assert is_noise_change(0.1, 0.04)

    def test_within_half_not_flagged(self):
        assert not is_noise_change(0.1, 0.14)
        assert not is_noise_change(0.1, 0.07)
        assert not is_noise_change(0.1, 0.1)

    def test_exactly_half_is_not_more_than_half(self):
        """'More than 50 %' is strict: 2x is flagged, exactly /2 is not."""
        assert is_noise_change(0.1, 0.2)
        assert not is_noise_change(0.2, 0.1)
        assert not is_noise_change(0.1, 0.05)

    def test_symmetric_criterion(self):
        """Clear increases and decreases beyond the threshold flag equally."""
        assert is_noise_change(0.1, 0.25) and is_noise_change(0.25, 0.1)


class TestSyntheticVarianceIncrease:
    def test_variance_increase_detected(self):
        """Two 40-point segments, sigma 0.05 → 0.20: the boundary is flagged."""
        rng = np.random.default_rng(51)
        before = list(1.0 + rng.normal(0, 0.05, 40))
        after = list(1.0 + rng.normal(0, 0.20, 40))
        flagged = noise_changes([before, after], tier="daily")
        assert len(flagged) == 1
        idx, ratio = flagged[0]
        assert idx == 1
        assert 2.5 < ratio < 6.0  # around 4x, sampling slack

    def test_stable_series_not_flagged(self):
        rng = np.random.default_rng(52)
        segs = [list(1.0 + rng.normal(0, 0.1, 40)) for _ in range(3)]
        assert noise_changes(segs, tier="daily") == []

    def test_variance_decrease_detected(self):
        rng = np.random.default_rng(53)
        before = list(1.0 + rng.normal(0, 0.2, 40))
        after = list(1.0 + rng.normal(0, 0.05, 40))
        flagged = noise_changes([before, after], tier="daily")
        assert len(flagged) == 1
        assert flagged[0][1] < 0.5

    def test_multiple_boundaries(self):
        rng = np.random.default_rng(54)
        segs = [
            list(1.0 + rng.normal(0, 0.05, 40)),
            list(1.0 + rng.normal(0, 0.05, 40)),
            list(1.0 + rng.normal(0, 0.25, 40)),
        ]
        flagged = noise_changes(segs, tier="daily")
        assert [i for i, _r in flagged] == [2]

    def test_short_segment_sigma_none_skipped(self):
        rng = np.random.default_rng(55)
        segs = [
            list(rng.normal(1.0, 0.1, 1)),  # too short for sigma (n < 2)
            list(rng.normal(1.0, 0.1, 40)),
        ]
        assert segment_sigmas(segs, tier="daily")[0] is None
        assert noise_changes(segs, tier="daily") == []
