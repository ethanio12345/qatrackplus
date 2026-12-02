"""Unit tests for forecast backtest + selection persistence (task 5.2)."""

import datetime

import numpy as np
from django.test import TestCase
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.engine import forecast as fc
from qatrack.spc.services import forecasting


def _stationary(n=160, centre=1.0, sigma=0.05, seed=6):
    return list(centre + np.random.default_rng(seed).normal(0, sigma, n))


def _drift(n=160, start=1.0, slope=0.02, sigma=0.03, seed=5):
    rng = np.random.default_rng(seed)
    return list(start + slope * np.arange(n) + rng.normal(0, sigma, n))


def _series_with_segment(name="fc", values=None, eligible=True):
    unit = qa_utils.create_unit(name=f"FC-{name}")
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=models.SpcSeries.TIER_DAILY,
        forecast_eligible=eligible,
    )
    segment = models.SpcSegment.objects.create(
        series=series,
        valid_from=timezone.make_aware(datetime.datetime(2026, 1, 1)),
        source=models.SpcSegment.SOURCE_INITIAL,
        centre=float(np.median(values)) if values else None,
        n_points=len(values) if values else 0,
    )
    t = timezone.make_aware(datetime.datetime(2026, 1, 1))
    for v in values or []:
        t += datetime.timedelta(hours=24)
        models.SpcPoint.objects.create(
            series=series,
            segment=segment,
            work_completed=t,
            value_raw=float(v),
            value_clean=float(v),
        )
    return series, segment


class TestBacktest(TestCase):
    def test_winkler_penalises_missed_coverage(self):
        actual = np.array([1.2, 1.2])
        wide = fc.winkler_score(actual, np.array([0.8, 0.8]), np.array([1.2, 1.2]))
        tight_missing = fc.winkler_score(
            actual, np.array([1.0, 1.0]), np.array([1.1, 1.1])
        )
        assert float(np.mean(tight_missing)) > float(np.mean(wide))

    def test_backtest_scores_all_candidates(self):
        scores = fc.backtest_candidates(_stationary(), max_origins=2)
        assert scores
        assert any(n.startswith("arima_d") for n in scores)
        assert "theil_sen" in scores and "holt_damped" in scores
        for rec in scores.values():
            assert set(rec["per_horizon"]) == {"5", "20"}

    def test_backtest_reproducible(self):
        a = fc.backtest_candidates(_stationary(), max_origins=2, seed=9)
        b = fc.backtest_candidates(_stationary(), max_origins=2, seed=9)
        assert a == b

    def test_drift_series_prefers_trend_capable_method(self):
        scores = fc.backtest_candidates(_drift(), max_origins=2)
        winner = fc.select_candidate(scores)
        assert winner in ("theil_sen", "holt_damped") or winner.startswith("arima_d1")

    def test_stationary_series_avoids_the_differenced_model(self):
        """D5's honesty rule: on a stationary series the widening d=1
        intervals lose on interval score — the selection must NOT be an
        arima_d1 candidate."""
        scores = fc.backtest_candidates(_stationary(), max_origins=2)
        winner = fc.select_candidate(scores)
        assert not winner.startswith("arima_d1")

    def test_ties_go_to_the_simpler_method(self):
        scores = {
            "fancy": {"score": 1.0, "complexity": 9},
            "plain": {"score": 1.0 + 1e-12, "complexity": 1},
        }
        assert fc.select_candidate(scores) == "plain"

    def test_select_empty(self):
        assert fc.select_candidate({}) is None


class TestSelectionPersistence(TestCase):
    def test_selection_persisted_per_series(self):
        series, _seg = _series_with_segment("persist1", _stationary(seed=31))
        row = forecasting.refresh_series_forecast(series)
        assert row is not None
        assert row.selection["method"]
        assert row.backtest
        assert row.seed == 0

    def test_ineligible_series_reports_not_forecast(self):
        """5.4: ineligible series report 'not forecast' rather than being
        silently skipped."""
        series, _seg = _series_with_segment(
            "persist2", _stationary(seed=32), eligible=False
        )
        row = forecasting.refresh_series_forecast(series)
        assert row.state == models.SpcForecast.STATE_NOT_FORECAST

    def test_same_segment_refresh_is_free(self):
        """No segment change -> the persisted selection is reused untouched."""
        series, _seg = _series_with_segment("persist3", _stationary(seed=33))
        row1 = forecasting.refresh_series_forecast(series)
        as_of = row1.as_of
        row2 = forecasting.refresh_series_forecast(series)
        assert row2.pk == row1.pk and row2.as_of == as_of

    def test_segment_change_refreshes_selection(self):
        """A new era invalidates the fitted regime -> backtest re-runs and
        the persisted selection re-points at the new segment."""
        series, segment = _series_with_segment("persist4", _stationary(seed=34))
        row1 = forecasting.refresh_series_forecast(series)
        assert row1.selection["segment"]["segment_id"] == segment.pk

        # new era: new segment takes over the series
        t0 = timezone.make_aware(datetime.datetime(2026, 6, 1))
        seg2 = models.SpcSegment.objects.create(
            series=series,
            valid_from=t0,
            source=models.SpcSegment.SOURCE_EVENT,
            centre=1.0,
            n_points=0,
        )
        t = t0
        for v in _stationary(n=160, seed=35):
            t += datetime.timedelta(hours=24)
            models.SpcPoint.objects.create(
                series=series,
                segment=seg2,
                work_completed=t,
                value_raw=float(v),
                value_clean=float(v),
            )
        row2 = forecasting.refresh_series_forecast(series)
        assert row2.pk == row1.pk  # updated in place
        assert row2.as_of > row1.as_of
        assert row2.selection["segment"]["segment_id"] == seg2.pk
