"""Unit tests for red/amber states, resets and honest states (task 5.4)."""

import datetime

import numpy as np
from django.test import TestCase
from django.utils import timezone

from qatrack.spc import models
from qatrack.spc.services import forecasting
from qatrack.spc.tests.test_forecast_backtest import _series_with_segment, _stationary


def _summary(action_p7, action_p30, early_p7=0.0):
    return {
        0.01: {"p_within_7d": early_p7, "p_within_30d": min(1.0, early_p7 + 0.1)},
        0.02: {"p_within_7d": action_p7, "p_within_30d": action_p30},
        0.03: {"p_within_7d": action_p7 / 2, "p_within_30d": action_p30 / 2},
    }


class TestAlertRules(TestCase):
    def test_red_on_imminent_crossing(self):
        state = forecasting.alert_state(_summary(0.6, 0.9), 0.02, 0.01, [1.0])
        assert state == models.SpcForecast.STATE_RED

    def test_red_on_two_consecutive_beyond_action(self):
        state = forecasting.alert_state(_summary(0.1, 0.2), 0.02, 0.01, [0.021, 0.022])
        assert state == models.SpcForecast.STATE_RED

    def test_amber_on_30d_probability_only(self):
        state = forecasting.alert_state(_summary(0.1, 0.7), 0.02, 0.01, [1.0])
        assert state == models.SpcForecast.STATE_AMBER

    def test_amber_on_early_warning_7d(self):
        state = forecasting.alert_state(
            _summary(0.1, 0.2, early_p7=0.6), 0.02, 0.01, [1.0]
        )
        assert state == models.SpcForecast.STATE_AMBER

    def test_amber_on_directional_ewma(self):
        signal = models.SpcSignal(rule_outcomes={"ewma_breach": True}, status="warn")
        state = forecasting.alert_state(
            _summary(0.1, 0.2),
            0.02,
            0.01,
            [0.008, 0.009],
            latest_signal=signal,
            centre=0.0,
        )
        assert state == models.SpcForecast.STATE_AMBER

    def test_ok_when_nothing_fires(self):
        state = forecasting.alert_state(
            _summary(0.05, 0.04, early_p7=0.03), 0.02, 0.01, [1.0]
        )
        assert state == models.SpcForecast.STATE_OK

    def test_beyond_action_needs_TWO_consecutive(self):
        state = forecasting.alert_state(_summary(0.1, 0.2), 0.02, 0.01, [0.005, 0.021])
        assert state == models.SpcForecast.STATE_OK


class TestRefreshStates(TestCase):
    def test_ineligible_reports_not_forecast(self):
        series, _seg = _series_with_segment("st1", _stationary(seed=41), eligible=False)
        row = forecasting.refresh_series_forecast(series)
        assert row.state == models.SpcForecast.STATE_NOT_FORECAST

    def test_short_segment_insufficient_since_boundary(self):
        series, seg = _series_with_segment("st2", _stationary(n=10, seed=42))
        row = forecasting.refresh_series_forecast(series)
        assert row.state == models.SpcForecast.STATE_INSUFFICIENT
        assert row.insufficient_since == seg.valid_from.date()

    def test_full_segment_produces_levels_and_dates(self):
        series, _seg = _series_with_segment("st3", _stationary(seed=43))
        row = forecasting.refresh_series_forecast(
            series, start_date=datetime.date(2026, 12, 3)
        )
        # values ~1.0 sit far beyond the 0.02 action level -> the
        # two-consecutive rule correctly forces red
        assert row.state == models.SpcForecast.STATE_RED
        assert row.levels
        for level_rec in row.levels.values():
            assert set(level_rec) == {
                "p_within_7d",
                "p_within_30d",
                "median_date",
                "p05_date",
            }

    def test_no_crossing_marker_on_quiet_series_far_from_levels(self):
        """D5 honesty: centre 0.0, sigma 0.001 vs levels 0.01+ -> nothing
        crosses; the marker says so and the state stays ok."""
        series, _seg = _series_with_segment(
            "st4", list(np.random.default_rng(1).normal(0.0, 0.001, 160))
        )
        row = forecasting.refresh_series_forecast(series)
        assert row.selection["no_crossing_forecast"] is True
        assert row.state == models.SpcForecast.STATE_OK


class TestEventReset(TestCase):
    def test_reset_after_event_blocks_extrapolation(self):
        """A fresh boundary with few points: reset → insufficient since the
        boundary, selection/levels cleared — nothing extrapolates across the
        boundary."""
        series, _seg = _series_with_segment("rst1", _stationary(seed=51))
        first = forecasting.refresh_series_forecast(series)
        assert first.selection  # a real selection existed

        # event splits the era: a new segment opens with only 3 points
        t0 = timezone.make_aware(datetime.datetime(2026, 9, 1))
        seg2 = models.SpcSegment.objects.create(
            series=series,
            valid_from=t0,
            source=models.SpcSegment.SOURCE_EVENT,
            centre=1.0,
            n_points=0,
        )
        t = t0
        for v in [1.001, 0.999, 1.000]:
            t += datetime.timedelta(hours=24)
            models.SpcPoint.objects.create(
                series=series,
                segment=seg2,
                work_completed=t,
                value_raw=float(v),
                value_clean=float(v),
            )
        row = forecasting.reset_after_event(series)
        assert row.state == models.SpcForecast.STATE_INSUFFICIENT
        assert row.insufficient_since == t0.date()
        assert row.selection is None and row.levels is None

    def test_reset_with_full_new_segment_recomputes(self):
        series, _seg = _series_with_segment("rst2", _stationary(seed=52))
        forecasting.refresh_series_forecast(series)
        t0 = timezone.make_aware(datetime.datetime(2026, 9, 1))
        seg2 = models.SpcSegment.objects.create(
            series=series,
            valid_from=t0,
            source=models.SpcSegment.SOURCE_EVENT,
            centre=1.0,
            n_points=0,
        )
        t = t0
        for v in _stationary(n=160, seed=53):
            t += datetime.timedelta(hours=24)
            models.SpcPoint.objects.create(
                series=series,
                segment=seg2,
                work_completed=t,
                value_raw=float(v),
                value_clean=float(v),
            )
        row = forecasting.reset_after_event(series)
        # forecasts computed from POST-boundary data only
        assert row.selection["segment"]["segment_id"] == seg2.pk
        assert row.selection["n_points"] == 160
