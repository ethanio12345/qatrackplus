"""Settle-then-freeze + config + PELT jump tests (change spc-engine 3.9-3.11).

Merged from spc-nightly-and-web-ui: baselines are DEFINED over the segment's
first settling-window clean points (frozen past it — design D10) and PELT
subsamples candidates with jump=10 on long series (design D9).
"""

import numpy as np

from qatrack.spc import scope as scope_mod
from qatrack.spc.engine.baselines import (
    phase_i_baseline,
    settle_count_for_tier,
)
from qatrack.spc.engine.provisional import baseline_after_boundary
from qatrack.spc.engine.segments import jump_for_length, segment_points


class TestSettleConfig:
    def test_yaml_defaults(self):
        defaults, _areas = scope_mod.load_scope()
        settle = scope_mod.settle_points(defaults)
        assert settle == {"daily": 60, "weekly": 20, "monthly": 12, "quarterly": 6}
        assert scope_mod.settle_count_for_tier("daily", defaults) == 60
        assert scope_mod.settle_count_for_tier("monthly", defaults) == 12

    def test_override_wins(self):
        defaults = {"settle_points": {"daily": 45}}
        assert scope_mod.settle_count_for_tier("daily", defaults) == 45
        # other tiers keep the defaults
        assert scope_mod.settle_count_for_tier("weekly", defaults) == 20

    def test_missing_block_falls_back(self):
        assert scope_mod.settle_count_for_tier("daily", {}) == 60
        assert scope_mod.settle_count_for_tier("daily", None) == 60

    def test_engine_helper_reads_cfg(self):
        assert settle_count_for_tier("daily") == 60  # module default
        assert settle_count_for_tier("daily", {"daily": 30}) == 30
        assert settle_count_for_tier("daily", {"str": "keys"}) == 60


class TestSettleFreeze:
    def _long_segment(self, n=200, centre=5.0, sigma=0.1, seed=7):
        rng = np.random.default_rng(seed)
        return list(centre + rng.normal(0, sigma, n))

    def test_baseline_frozen_after_window(self):
        """Adding points beyond the settling window changes no estimate."""
        head = self._long_segment(n=60)
        more = self._long_segment(n=140, seed=8)
        frozen = phase_i_baseline(head + more, tier="daily", settle=60)
        at_window = phase_i_baseline(head, tier="daily", settle=60)
        assert frozen["settled"] is True
        assert frozen["centre"] == at_window["centre"]
        assert frozen["sigma_mr"] == at_window["sigma_mr"]

    def test_still_reestimates_inside_window(self):
        """12 -> 59 clean points: the baseline tracks the segment's points."""
        first = phase_i_baseline(
            self._long_segment(n=12, centre=5.0), tier="daily", settle=60
        )
        second = phase_i_baseline(
            self._long_segment(n=59, centre=5.0, seed=11), tier="daily", settle=60
        )
        assert first["settled"] is False
        assert second["settled"] is False
        assert first["centre"] != second["centre"]

    def test_n_points_counts_all_clean(self):
        values = self._long_segment(n=160)
        result = phase_i_baseline(values, tier="daily", settle=60)
        assert result["n_points"] == 160  # not the window
        assert result["settled"] is True

    def test_unsettled_short_segment(self):
        result = phase_i_baseline(self._long_segment(n=30), tier="daily", settle=60)
        assert result["settled"] is False

    def test_settled_marked_without_settle_arg(self):
        result = phase_i_baseline(self._long_segment(n=160), tier="daily")
        assert result["settled"] is False  # no window given -> never "settled"

    def test_provisional_passthrough(self):
        """settled surfaces through baseline_after_boundary."""
        values = self._long_segment(n=80)
        state = baseline_after_boundary(
            values, tier="daily", previous_centre=5.0, previous_sigma=0.1, settle=60
        )
        assert state["settled"] is True
        assert state["mode"] == "full"
        short = baseline_after_boundary(
            self._long_segment(n=20),
            tier="daily",
            previous_centre=5.0,
            previous_sigma=0.1,
            settle=60,
        )
        assert short["settled"] is False


class TestPeltJump:
    def _step(self, n=600, seed=3):
        rng = np.random.default_rng(seed)
        return list(5.0 + rng.normal(0, 0.1, n // 2)) + list(
            7.0 + rng.normal(0, 0.1, n - n // 2)
        )

    def test_jump_selection(self):
        assert jump_for_length(300) == 1
        assert jump_for_length(301) == 10
        assert jump_for_length(50) == 1

    def test_long_series_jump10_finds_the_step(self):
        bounds = segment_points(self._step(600), tier="daily")
        assert len(bounds) >= 1
        # the detected boundary lands at the step (within the jump tolerance)
        assert min(abs(b - 300) for b in bounds) <= 10

    def test_boundaries_within_3_of_jump1(self):
        """Equivalence claim of design D9 on a step + drift fixture."""
        rng = np.random.default_rng(9)
        drift = np.linspace(0, 0.6, 400)
        values = list(5.0 + rng.normal(0, 0.1, 400) + drift) + list(
            8.0 + rng.normal(0, 0.1, 400)
        )
        from qatrack.spc.engine.segments import _pelt_indices

        big = _pelt_indices(values, min_size=10)  # jump=10 (>300 points)
        # force the exact setting for comparison
        import ruptures as rpt

        signal = np.asarray(values, dtype=float).reshape(-1, 1)
        exact = [
            int(b)
            for b in rpt.Pelt(model="rbf", min_size=10, jump=1)
            .fit(signal)
            .predict(pen=10)[:-1]
        ]
        assert big, "jump=10 found no boundaries"
        assert exact, "jump=1 found no boundaries"
        for b in big:
            assert any(abs(b - e) <= 3 for e in exact), (big, exact)

    def test_short_series_unchanged(self):
        rng = np.random.default_rng(5)
        values = list(5.0 + rng.normal(0, 0.1, 40)) + list(7.0 + rng.normal(0, 0.1, 40))
        bounds = segment_points(values, tier="daily")
        assert 0 in bounds  # convention: first segment starts at 0
        interior = [b for b in bounds if b > 0]
        assert len(interior) == 1
        assert abs(interior[0] - 40) <= 1
