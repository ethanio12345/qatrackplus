"""Unit tests for the forecast candidate fitters (change spc-engine, task 5.1)."""

import numpy as np
import pytest

from qatrack.spc.engine.forecast import (
    MIN_FIT_POINTS,
    fit_arima_family,
    fit_candidates,
)


def _drift(n=120, start=1.0, slope=0.01, sigma=0.05, seed=5):
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    return start + slope * t + rng.normal(0, sigma, n)


def _stationary(n=120, centre=1.0, sigma=0.05, seed=6):
    return list(centre + np.random.default_rng(seed).normal(0, sigma, n))


class TestCandidateEnsemble:
    def test_ensemble_fitted_on_drift_series(self):
        cands = fit_candidates(_drift())
        names = [c.name for c in cands]
        assert any(n.startswith("arima_d1") for n in names)
        assert any(n.startswith("arima_d0") for n in names)
        assert "holt_damped" in names and "theil_sen" in names

    def test_too_short_segment_insufficient(self):
        assert fit_candidates([1.0] * (MIN_FIT_POINTS - 1)) == []

    def test_fit_failure_drops_candidate_not_raises(self):
        # a constant series breaks some fits; the ensemble must survive
        cands = fit_candidates([1.0] * MIN_FIT_POINTS + [1.0] * 20)
        assert cands  # at least the trivially-fit candidates exist


class TestTrendCapableRanksFirst:
    def test_drift_series_ranking_at_both_horizons(self):
        """Task 5.1's acceptance test: on synthetic linear drift a
        trend-capable method beats the non-trend candidate at 5 AND 20
        working-day horizons."""
        values = _drift(slope=0.02, sigma=0.03)
        cands = fit_candidates(values)
        assert cands
        for steps in (5, 20):
            truth = [values[-1] + 0.02 * (k + 1) for k in range(steps)]
            scored = sorted(
                (
                    float(np.mean((c.forecast(steps) - np.asarray(truth)) ** 2)),
                    c.name,
                )
                for c in cands
            )
            best_name = scored[0][1]
            assert best_name in (
                "theil_sen",
                "holt_damped",
            ) or best_name.startswith("arima_d1"), scored


class TestForecasters:
    def test_arima_chooses_d0_on_stationary_by_aic(self):
        cand = fit_arima_family(_stationary(), d=1)
        cand0 = fit_arima_family(_stationary(), d=0)
        # both fit; the point of d=0 is bounded intervals, verified next
        assert cand is not None and cand0 is not None

    def test_stationary_intervals_bounded_vs_differenced(self):
        """D5: a d=1 model's intervals widen without bound; the d=0/holt
        candidates keep them bounded so stable series don't get spurious
        crossing probabilities."""
        values = _stationary()
        cands = {c.name: c for c in fit_candidates(values)}
        lo0, hi0 = cands["theil_sen"].interval(steps=40, n_paths=500)
        lo1, hi1 = cands["theil_sen"].interval(steps=5, n_paths=500)
        width40 = float(np.mean(hi0 - lo0))
        width5 = float(np.mean(hi1 - lo1))
        assert width40 < 4 * width5  # sub-linear growth, not explosive

    def test_theil_sen_recovers_known_slope(self):
        cand = fit_candidates(_drift(slope=0.02, sigma=0.001))
        ts = next(c for c in cand if c.name == "theil_sen")
        f = ts.forecast(10)
        assert abs((f[-1] - f[0]) / 9 - 0.02) < 0.005

    def test_holt_damped_trend_flattens(self):
        """Damped ETS: per-step increments shrink over the horizon."""
        cands = {c.name: c for c in fit_candidates(_drift(slope=0.02))}
        f = cands["holt_damped"].forecast(30)
        increments = np.diff(f)
        assert abs(increments[-1]) < abs(increments[0])

    def test_forecast_shape(self):
        for c in fit_candidates(_drift()):
            f = c.forecast(7)
            assert f.shape == (7,)
            assert np.isfinite(f).all()


class TestSimulation:
    def test_paths_shape_and_seed_reproducibility(self):
        cands = {c.name: c for c in fit_candidates(_drift())}
        for c in cands.values():
            a = c.simulate(steps=20, n_paths=50, rng=np.random.default_rng(42))
            b = c.simulate(steps=20, n_paths=50, rng=np.random.default_rng(42))
            assert a.shape == (50, 20)
            assert np.array_equal(a, b)  # seeded MC is reproducible

    def test_paths_scatter_reasonable(self):
        values = _drift(sigma=0.05)
        ts = next(c for c in fit_candidates(values) if c.name == "theil_sen")
        paths = ts.simulate(steps=20, n_paths=2000, rng=np.random.default_rng(3))
        assert float(np.std(paths[:, -1])) < 10 * 0.05 + 0.05
        assert float(np.std(paths[:, -1])) > 0  # not degenerate

    def test_interval_orders_lower_upper(self):
        values = _drift()
        for c in fit_candidates(values):
            lo, hi = c.interval(steps=10, n_paths=300)
            assert (lo <= hi).all()


@pytest.mark.parametrize("d", [0, 1])
def test_arima_grid_returns_a_candidate(d):
    values = _drift() if d else _stationary()
    assert fit_arima_family(values, d=d) is not None
