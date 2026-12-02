"""Tests for the nightly orchestrator + fleet stats (change spc-engine, 5.5)."""

import datetime

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services import fleet, forecasting, nightly
from qatrack.spc.tests.test_forecast_backtest import _stationary


def _forecast_series(name, n, seed, eligible=True, centre=0.0):
    """Series with ONE initial segment and n clean points."""
    unit = qa_utils.create_unit(name=f"NL-{name}")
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
        centre=centre,
        n_points=n,
    )
    t = timezone.make_aware(datetime.datetime(2026, 1, 1))
    for v in _stationary(n=n, centre=centre, seed=seed):
        t += datetime.timedelta(hours=24)
        models.SpcPoint.objects.create(
            series=series,
            segment=segment,
            work_completed=t,
            value_raw=float(v),
            value_clean=float(v),
        )
    return series, segment


class TestForecastRefreshPass(TestCase):
    def test_eligible_populated_insufficient_marked(self):
        """5.5's acceptance: a refresh pass populates SpcForecast for
        eligible series with >= modelling-floor points and marks the rest
        insufficient."""
        full, _seg_full = _forecast_series("nlfull", 160, seed=61)
        _short, _seg_short = _forecast_series("nlshort", 8, seed=62)

        result = forecasting.refresh_series_forecasts()
        assert result["refreshed"] >= 1

        full.refresh_from_db()
        row_full = full.forecasts.order_by("-as_of").first()
        assert row_full is not None and row_full.selection
        assert row_full.state in (
            models.SpcForecast.STATE_OK,
            models.SpcForecast.STATE_AMBER,
            models.SpcForecast.STATE_RED,
        )

        short = models.SpcSeries.objects.get(name="nlshort")
        row_short = short.forecasts.order_by("-as_of").first()
        assert row_short.state == models.SpcForecast.STATE_INSUFFICIENT
        assert row_short.insufficient_since is not None

    def test_ineligible_series_never_in_the_bulk_pass(self):
        """The bulk pass iterates eligible series only; an ineligible series
        has no forecast row (the UI renders absence as 'not forecast'), and
        a direct refresh records the explicit state."""
        series, _seg = _forecast_series("nlnf", 160, seed=63, eligible=False)
        forecasting.refresh_series_forecasts()
        assert series.forecasts.count() == 0  # absent == not forecast
        row = forecasting.refresh_series_forecast(series)
        assert row.state == models.SpcForecast.STATE_NOT_FORECAST


class TestFleetStats(TestCase):
    def _fleet_series(
        self, uname, number, val, family="isocentergroup_isocentererror_mm"
    ):
        unit = qa_utils.create_unit(name=uname)
        unit.number = number
        unit.save()
        test = qa_utils.create_test(name=f"iso_{uname}")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"iso:{uname}",
            name=f"iso_{uname}",
            tier=models.SpcSeries.TIER_DAILY,
            metric_family=family,
            fleet_eligible=True,
        )
        models.SpcPoint.objects.create(
            series=series,
            work_completed=timezone.make_aware(datetime.datetime(2026, 11, 1, 9)),
            value_raw=val,
            value_clean=val,
        )
        return series

    def test_median_mad_and_deviations(self):
        """Three units' geometry values for one family-date: median 1.0,
        MAD 0.1 (median of |0.1, 0, 0.4|), the outlier flags at 4 MAD."""
        for uname, number, val in [
            ("FA", 101, 0.90),
            ("FB", 102, 1.00),
            ("FC", 103, 1.40),
        ]:
            self._fleet_series(uname, number, val)
        result = fleet.refresh_fleet_stats(days=90, end_date=datetime.date(2026, 11, 1))
        assert result["families"] == 1 and result["rows"] == 1
        stat = models.FleetStat.objects.get(
            metric_family="isocentergroup_isocentererror_mm",
            date=datetime.date(2026, 11, 1),
        )
        assert abs(stat.median - 1.0) < 1e-9
        assert abs(stat.mad - 0.1) < 1e-9
        assert stat.deviations == {"101": -1.0, "102": 0.0, "103": 4.0}

    def test_idempotent_update(self):
        for i, val in enumerate([0.9, 1.0, 1.4]):
            self._fleet_series(f"ID{i}", 201 + i, val)
        fleet.refresh_fleet_stats(days=90, end_date=datetime.date(2026, 11, 1))
        fleet.refresh_fleet_stats(days=90, end_date=datetime.date(2026, 11, 1))
        assert models.FleetStat.objects.count() == 1  # updated, not duplicated


class TestNightlyCommand(TestCase):
    def test_command_runs_the_stages(self):
        """The 5.5 orchestrator: the forecast stage populates eligible
        series; stages run gracefully with no shares configured."""
        full, _seg = _forecast_series("cmdnight", 160, seed=71)
        call_command(
            "spc_nightly",
            "--skip-ingest",
            "--skip-verify",
            "--skip-fleet",
            "--skip-scan",
            "--budget-min",
            "5",
        )
        full.refresh_from_db()
        row = full.forecasts.order_by("-as_of").first()
        assert row is not None and row.selection

    def test_run_nightly_service_contract(self):
        """The 3.16 service remains the ingest/verify core the command wraps."""
        summary = nightly.run_nightly(
            budget_minutes_value=5,
            verify_fraction_value=1.0,
            skip_ingest=True,
        )
        assert summary["verification"]["verified"] >= 0
        assert "ingest" not in summary
