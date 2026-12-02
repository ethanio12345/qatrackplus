"""Unit tests for Monte-Carlo crossing times (change spc-engine, task 5.3)."""

import datetime

import numpy as np

from qatrack.spc.engine.forecast import (
    DEFAULT_MC_PATHS,
    crossing_summary,
    first_crossing_steps,
    fit_candidates,
    simulate_crossings,
    working_day_dates,
)


def _drift_to(n=140, start=0.2, slope=0.02, sigma=0.05, seed=12):
    """A series drifting from +0.2 % toward/beyond +3 % at ~2 %/100 d."""
    rng = np.random.default_rng(seed)
    return list(start + slope * np.arange(n) + rng.normal(0, sigma, n))


class TestFirstCrossing:
    def test_steps_and_inf(self):
        paths = np.array(
            [
                [0.5, 0.9, 1.2, 3.0],  # crosses 1.0 at step 2
                [0.0, 0.1, 0.2, 0.3],  # never crosses
                [2.0, 2.5, 2.6, 2.7],  # crosses at step 0
            ]
        )
        steps = first_crossing_steps(paths, 1.0)
        assert list(steps) == [2.0, np.inf, 0.0]

    def test_two_sided(self):
        paths = np.array([[-1.5, -2.0, -2.0, -2.0]])
        assert first_crossing_steps(paths, 1.0)[0] == 0.0
        assert first_crossing_steps(paths, 3.0)[0] == np.inf


class TestWorkingDays:
    def test_skips_weekends(self):
        # Wed 2026-01-07 -> the next 5 working days: Thu 8, Fri 9, Mon 12,
        # Tue 13, Wed 14
        start = datetime.date(2026, 1, 7)
        days = working_day_dates(start, 5)
        assert days[0] == datetime.date(2026, 1, 8)
        assert days[-1] == datetime.date(2026, 1, 14)
        assert all(d.weekday() < 5 for d in days)

    def test_holiday_calendar_pluggable(self):
        start = datetime.date(2026, 1, 7)
        days = working_day_dates(start, 2, holidays={datetime.date(2026, 1, 8)})
        assert days == [datetime.date(2026, 1, 9), datetime.date(2026, 1, 12)]


class TestCrossingSummary:
    def test_ordered_probabilities_on_drifting_series(self):
        """Acceptance: on a synthetic drifting output series the smaller
        level crosses first — P(1%) >= P(2%) >= P(3%) within 30 d, and the
        median dates are ordered the same way."""
        cand = fit_candidates(_drift_to())[0]
        summary = crossing_summary(
            cand.simulate(steps=90, n_paths=4000, rng=np.random.default_rng(7)),
            [1.0, 2.0, 3.0],
        )
        p1 = summary[1.0]["p_within_30d"]
        p2 = summary[2.0]["p_within_30d"]
        p3 = summary[3.0]["p_within_30d"]
        assert p1 >= p2 >= p3
        m1, m2, m3 = (
            summary[1.0]["median_date"],
            summary[2.0]["median_date"],
            summary[3.0]["median_date"],
        )
        if None not in (m1, m2):
            assert m1 <= m2
        if None not in (m2, m3):
            assert m2 <= m3

    def test_reproducible_with_fixed_seed(self):
        cand = fit_candidates(_drift_to())[0]
        a = simulate_crossings(cand, [1.0, 2.0], seed=123, n_paths=2000)
        b = simulate_crossings(cand, [1.0, 2.0], seed=123, n_paths=2000)
        assert a == b

    def test_stationary_far_from_levels_never_crosses(self):
        cand = fit_candidates(_stationary_like())[0]
        summary = simulate_crossings(cand, [10.0, 20.0], seed=1, n_paths=1000)
        assert summary[10.0]["p_within_30d"] == 0.0
        assert summary[10.0]["median_date"] is None

    def test_summary_shape_and_dates(self):
        cand = fit_candidates(_drift_to())[0]
        summary = simulate_crossings(cand, [1.0], seed=5, n_paths=500)
        rec = summary[1.0]
        assert 0.0 <= rec["p_within_7d"] <= 1.0
        assert rec["p_within_7d"] <= rec["p_within_30d"]
        if rec["median_date"] is not None:
            assert rec["p05_date"] <= rec["median_date"]
        assert isinstance(rec["median_date"], (datetime.date, type(None)))

    def test_default_path_count(self):
        assert DEFAULT_MC_PATHS == 10000


def _stationary_like(n=140, centre=0.0, sigma=0.05, seed=14):
    return list(centre + np.random.default_rng(seed).normal(0, sigma, n))
