"""Validation suite tests (change spc-engine, task 7.1)."""

import datetime

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services import validation


def _unit(name="VAL"):
    return qa_utils.create_unit(name=name)


class TestPositiveControls(TestCase):
    def test_boundary_at_event_date_is_a_hit(self):
        unit = qa_utils.create_unit(name="LA999: H123456")  # suffix-style name
        test = qa_utils.create_test(name="valout")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
            name="valout",
            tier=models.SpcSeries.TIER_DAILY,
        )
        models.SpcSegment.objects.create(
            series=series,
            valid_from=timezone.make_aware(datetime.datetime(2026, 5, 1, 6)),
            source=models.SpcSegment.SOURCE_EVENT,
            centre=1.0,
        )
        event = models.SpcEvent.objects.create(
            unit=unit,
            date=datetime.date(2026, 5, 1),
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
            check_type="BeamCheckTemplate6x",
        )
        event.affected_series.add(series)
        models.SpcSegment.objects.filter(series=series).update(event=event)
        # a point in the window: without data near the event the row is
        # excluded from the hit-rate denominator by design
        models.SpcPoint.objects.create(
            series=series,
            work_completed=timezone.make_aware(datetime.datetime(2026, 5, 2)),
            value_raw=1.0,
            value_clean=1.0,
        )

        results, fk_rate, cp_rate, _n_rows, _n_nodata = validation.positive_controls()
        assert fk_rate == 1.0 and cp_rate == 1.0
        assert results[0]["fk_linked"] == 1

    def test_monthly_series_gets_wide_window(self):
        """A monthly series' first post-event point lands up to a month
        later — the tier-aware window must catch it (not ±3 days)."""
        unit = qa_utils.create_unit(name="VAL1b")
        test = qa_utils.create_test(name="valmo")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
            name="valmo",
            tier=models.SpcSeries.TIER_MONTHLY,
        )
        event = models.SpcEvent.objects.create(
            unit=unit,
            date=datetime.date(2026, 5, 1),
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
            check_type="MPCMonthlyTemplate",
        )
        event.affected_series.add(series)
        models.SpcSegment.objects.create(
            series=series,
            valid_from=timezone.make_aware(datetime.datetime(2026, 5, 20)),
            source=models.SpcSegment.SOURCE_CHANGE_POINT,
            centre=1.0,
        )
        models.SpcPoint.objects.create(
            series=series,
            work_completed=timezone.make_aware(datetime.datetime(2026, 5, 20)),
            value_raw=1.0,
            value_clean=1.0,
        )
        _results, _fk_rate, cp_rate, _n, _nd = validation.positive_controls()
        assert cp_rate == 1.0

    def test_event_without_boundary_is_a_miss(self):
        unit = qa_utils.create_unit(name="VAL2")
        test = qa_utils.create_test(name="valout2")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
            name="valout2",
            tier=models.SpcSeries.TIER_DAILY,
        )
        event = models.SpcEvent.objects.create(
            unit=unit,
            date=datetime.date(2026, 5, 1),
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
            check_type="BeamCheckTemplate6x",
        )
        event.affected_series.add(series)
        models.SpcPoint.objects.create(
            series=series,
            work_completed=timezone.make_aware(datetime.datetime(2026, 5, 1, 12)),
            value_raw=1.0,
            value_clean=1.0,
        )
        results, fk_rate, _cp_rate, _n, _nd = validation.positive_controls()
        assert fk_rate == 0.0 and results[0]["fk_linked"] == 0


class TestKnownEpisodesAndHazards(TestCase):
    def test_episode_flagged_by_suffix_style_name(self):
        unit = qa_utils.create_unit(name="Outback: H192362")
        test = qa_utils.create_test(name="out6x")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
            name="out6x",
            tier=models.SpcSeries.TIER_DAILY,
        )
        _ = series
        point = models.SpcPoint.objects.create(
            series=series,
            work_completed=timezone.now(),
            value_raw=1.0,
            value_clean=1.0,
        )
        models.SpcSignal.objects.create(
            series=series,
            point=point,
            work_completed=point.work_completed,
            rule_outcomes={},
            status="action",
        )
        episodes, filtered, global_hazards, global_range = validation.known_episodes()
        outback = next(ep for ep in episodes if ep["unit"] == "Outback")
        assert outback["flagged"] is True
        la524 = next(ep for ep in episodes if ep["unit"] == "LA524")
        assert la524["flagged"] is False  # no data for it in this test DB
        assert filtered  # entries exist for LA512/LA414
        assert global_hazards == 0

    def test_out_of_scope_unit_reported_as_such(self):
        qa_utils.create_unit(name="LA512: H191182")  # unit exists, no SPC series
        _episodes, filtered, _gh, _gr = validation.known_episodes()
        la512 = next(hf for hf in filtered if hf["unit"] == "LA512")
        assert la512["status"] == "out_of_scope"

    def test_hazard_reaching_statistics_is_flagged_check(self):
        unit = qa_utils.create_unit(name="LA512b: H1")
        test = qa_utils.create_test(name="bad")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
            name="bad",
            tier=models.SpcSeries.TIER_DAILY,
        )
        models.SpcPoint.objects.create(
            series=series,
            work_completed=timezone.now(),
            value_raw=99999.0,
            value_clean=99999.0,  # hazard leaked into clean values
        )
        _episodes, filtered, global_hazards, _gr = validation.known_episodes()
        la512 = next(hf for hf in filtered if hf["unit"] == "LA512")
        assert la512["status"] == "check"
        assert global_hazards == 1


class TestFalseAlarmRate(TestCase):
    def test_stable_unit_meets_target(self):
        unit = _unit("VAL3")
        event = models.SpcEvent.objects.create(
            unit=unit,
            date=timezone.localdate() - datetime.timedelta(days=330),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        _ = event
        far = validation.false_alarm_rate()
        assert far["meets_target"] is True
        assert far["worst_unit_rate_per_month"] < 1.0

    def test_flooded_unit_fails_target(self):
        unit = _unit("VAL4")
        today = timezone.localdate()
        for i in range(5):
            models.SpcEvent.objects.create(
                unit=unit,
                date=today - datetime.timedelta(days=30 * i),
                type=models.SpcEvent.TYPE_UNKNOWN,
                source=models.SpcEvent.SOURCE_INFERRED,
                status=models.SpcEvent.STATUS_CANDIDATE,
            )
        far = validation.false_alarm_rate()
        assert far["meets_target"] is False


class TestBacktestTable(TestCase):
    def test_aggregates_persisted_scores(self):
        unit = _unit("VAL5")
        test = qa_utils.create_test(name="valfc")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
            name="valfc",
            tier=models.SpcSeries.TIER_DAILY,
            forecast_eligible=True,
        )
        models.SpcForecast.objects.create(
            series=series,
            as_of=timezone.now(),
            state=models.SpcForecast.STATE_OK,
            selection={"method": "theil_sen"},
            backtest={
                "theil_sen": {
                    "score": 0.1,
                    "per_horizon": {"5": {"rmse": 0.05, "winkler": 0.2}},
                },
                "arima_d1_p1_q0": {
                    "score": 0.3,
                    "per_horizon": {"5": {"rmse": 0.15, "winkler": 0.6}},
                },
            },
        )
        table = validation.backtest_table()
        assert table["selection_counts"]["theil_sen"] == 1
        stats = table["methods"]["theil_sen"]["5"]
        assert abs(stats["mean_rmse"] - 0.05) < 1e-9
        assert stats["n_series"] == 1


class TestCommand(TestCase):
    def test_spc_validate_writes_report(self):
        _unit("VAL6")
        call_command("spc_validate")

        from qatrack.reports.qa_archive import default_out_dir

        path = default_out_dir() + "/spc_validate_report.md"
        content = open(path).read()
        assert "SPC retrospective validation" in content
        assert "False-alarm rate" in content
