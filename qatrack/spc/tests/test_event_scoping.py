"""Fix-round tests: event scoping (A3), machine-wide rule (A2), source=event
(A4), data_error exclusion (A1), voided_by audit (C3), within-segment noise
monitor (C2).
"""

import datetime

import numpy as np
from django.test import TestCase
from django.utils import timezone

from qatrack.accounts.tests import utils as accounts_utils
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services import event_scoping
from qatrack.spc.services import events as events_service
from qatrack.spc.services.recompute import recompute_series


def _aware(y, m, d, hour=9):
    return timezone.make_aware(datetime.datetime(y, m, d, hour, 0))


class ScopingBase(TestCase):
    def setUp(self):
        self.unit = qa_utils.create_unit(name="LA524")

    def _series(self, slug_metric, energy="6x", name=None):
        test = qa_utils.create_test(name=name or slug_metric)
        return models.SpcSeries.objects.create(
            unit=self.unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{self.unit.pk}:{slug_metric}_{energy}:raw",
            name=name or slug_metric,
            tier=models.SpcSeries.TIER_DAILY,
            energy=energy,
        )


class TestRebaselineScoping(ScopingBase):
    def setUp(self):
        super().setUp()
        self.beam6x = self._series("beamgroup_beamoutputchange_pct", "6x")
        self.beam6fff = self._series("beamgroup_beamoutputchange_pct", "6fff")
        self.iso = self._series("isocentergroup_isocentererror_mm", "6x")
        self.gantry = self._series("gantrygroup_gantryerror_deg", "6x")
        self.couch = self._series("couchgroup_coucherror_mm", "6x")
        self.collim = self._series("collimationgroup_jawposition_mm", "6x")
        self.leaf = self._series("collimationdevicesgroup_mlcgroup_mlcleaf56_mm", "6x")
        self.constancy = self._series("dailyoutput_pct", "6x")  # non-MPC

    def _scoped(self, check_type):
        return set(
            event_scoping.rebaseline_series_qs(self.unit, check_type).values_list(
                "pk", flat=True
            )
        )

    def test_beam_template_scopes_to_beam_family_and_energy(self):
        scoped = self._scoped("BeamCheckTemplate6x")
        assert scoped == {self.beam6x.pk}

    def test_beam_fff_energy_normalises(self):
        """Templates write 6xFFF; production series energies are 6fff."""
        assert self._scoped("BeamCheckTemplate6xFFF") == {self.beam6fff.pk}

    def test_geometry_scopes_iso_and_gantry_not_couch(self):
        assert self._scoped("GeometryCheckTemplate6xMVkV") == {
            self.iso.pk,
            self.gantry.pk,
        }

    def test_geometry_enhanced_couch_includes_couch(self):
        scoped = self._scoped("GeometryCheckTemplate6xMVkVEnhancedCouch")
        assert scoped == {self.iso.pk, self.gantry.pk, self.couch.pk}

    def test_mlc_template_scopes_collimation_and_leaves(self):
        assert self._scoped("EnhancedMLCCheckTemplate6x") == {
            self.collim.pk,
            self.leaf.pk,
        }

    def test_unknown_template_falls_back_to_all_mpc_families(self):
        scoped = self._scoped("SomethingElseTemplate6x")
        assert self.constancy.pk not in scoped
        assert {self.beam6x.pk, self.iso.pk, self.gantry.pk, self.leaf.pk} <= scoped

    def test_scope_event_sets_m2m(self):
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 2, 6),
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
            check_type="BeamCheckTemplate6x",
        )
        n = event_scoping.scope_event(event)
        assert n == 1
        assert list(event.affected_series.values_list("pk", flat=True)) == [
            self.beam6x.pk
        ]


class TestMachineWideRule(ScopingBase):
    def _points_and_recompute(self, n=30, centre=5.0):
        test = qa_utils.create_test(name="output")
        series = models.SpcSeries.objects.create(
            unit=self.unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{self.unit.pk}:{test.slug}:raw",
            name="output",
            tier=models.SpcSeries.TIER_DAILY,
        )
        t = _aware(2026, 1, 1)
        for _ in range(n):
            t += datetime.timedelta(hours=24)
            models.SpcPoint.objects.create(
                series=series, work_completed=t, value_raw=centre, value_clean=centre
            )
        recompute_series(series)
        return series

    def test_imported_event_empty_m2m_is_machine_wide(self):
        series = self._points_and_recompute()
        models.SpcEvent.objects.create(
            unit=self.unit,
            date=_aware(2026, 1, 10).date(),
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
            check_type="BeamCheckTemplate6x",  # unscoped legacy event
        )
        recompute_series(series)
        assert series.segments.count() == 2  # machine-wide boundary applied

    def test_manual_event_empty_m2m_applies_to_nothing(self):
        series = self._points_and_recompute()
        models.SpcEvent.objects.create(
            unit=self.unit,
            date=_aware(2026, 1, 10).date(),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_MANUAL,
            status=models.SpcEvent.STATUS_CONFIRMED,
        )  # confirmed via API with no affected series
        recompute_series(series)
        assert series.segments.count() == 1  # NOT machine-wide

    def test_scoped_event_boundary_marks_segment_source_event(self):
        """A4: segments starting on an event boundary carry source=event
        and the event FK — durable and visible in the UI."""
        series = self._points_and_recompute()
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=_aware(2026, 1, 10).date(),
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
            check_type="BeamCheckTemplate6x",
        )
        event.affected_series.set([series])
        recompute_series(series)
        assert series.segments.count() == 2
        second = series.segments.order_by("valid_from").last()
        assert second.source == models.SpcSegment.SOURCE_EVENT
        assert second.event_id == event.pk


class TestDataErrorExclusion(ScopingBase):
    def test_excluded_point_is_out_of_the_statistics(self):
        """A1: a data_error point must not feed centre/sigma/monitoring."""
        rng = np.random.default_rng(21)
        test = qa_utils.create_test(name="output")
        series = models.SpcSeries.objects.create(
            unit=self.unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{self.unit.pk}:{test.slug}:raw",
            name="output",
            tier=models.SpcSeries.TIER_DAILY,
        )
        values = list(5.0 + rng.normal(0, 0.05, 29))
        t = _aware(2026, 1, 1)
        created = []
        for i, v in enumerate(values):
            t += datetime.timedelta(hours=24)
            created.append(
                models.SpcPoint(
                    series=series,
                    work_completed=t,
                    value_raw=float(v),
                    value_clean=float(v),
                )
            )
        models.SpcPoint.objects.bulk_create(created)
        recompute_series(series)
        centre_before = series.segments.first().centre

        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=_aware(2026, 1, 2).date(),  # exclude the 2nd point
            type=models.SpcEvent.TYPE_DATA_ERROR,
            source=models.SpcEvent.SOURCE_MANUAL,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        event.affected_series.set([series])
        events_service.confirm_event(event, accounts_utils.create_user(uname="de"))
        point = series.points.get(work_completed__date=_aware(2026, 1, 2).date())
        assert point.value_clean is None  # excluded from the statistics
        assert point.filtered is True
        assert point.value_raw is not None  # raw kept for undo

        events_service.void_event(event, accounts_utils.create_user(uname="de2"))
        point.refresh_from_db()
        assert point.value_clean == point.value_raw  # restored
        assert point.filtered is False
        assert abs(centre_before - series.segments.first().centre) < 1e-9


class TestVoidedBy(ScopingBase):
    def test_undo_records_who(self):
        user = accounts_utils.create_user(uname="undoer")
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=_aware(2026, 1, 10).date(),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_MANUAL,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        events_service.void_event(event, user)
        event.refresh_from_db()
        assert event.voided_by == user
        assert event.voided_at is not None


class TestLabelGuard(ScopingBase):
    def test_label_rejected_for_confirmed_events(self):
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=_aware(2026, 1, 10).date(),
            type=models.SpcEvent.TYPE_MACHINE_CALIBRATION,
            source=models.SpcEvent.SOURCE_MANUAL,
            status=models.SpcEvent.STATUS_CONFIRMED,
        )
        import pytest

        with pytest.raises(ValueError):
            events_service.label_event(event, models.SpcEvent.TYPE_DATA_ERROR)


class TestWithinSegmentNoiseMonitor(ScopingBase):
    def test_variance_regime_change_without_mean_shift_is_flagged(self):
        """C2: PELT cannot split pure-variance regimes — the tail monitor
        catches a widening scatter against the frozen baseline."""
        rng = np.random.default_rng(77)
        test = qa_utils.create_test(name="output")
        series = models.SpcSeries.objects.create(
            unit=self.unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{self.unit.pk}:{test.slug}:raw",
            name="output",
            tier=models.SpcSeries.TIER_DAILY,
        )
        values = list(5.0 + rng.normal(0, 0.05, 80)) + list(
            5.0 + rng.normal(0, 0.12, 30)
        )  # no mean shift; noise subtly widens (PELT leaves it unsplit)
        t = _aware(2026, 1, 1)
        for v in values:
            t += datetime.timedelta(hours=24)
            models.SpcPoint.objects.create(
                series=series,
                work_completed=t,
                value_raw=float(v),
                value_clean=float(v),
            )
        recompute_series(series)
        assert series.segments.count() == 1  # no mean step -> no split
        tail = series.points.order_by("-work_completed")[:5]
        assert any(
            s.noise_changed and "noise_changed" in s.rule_outcomes
            for s in models.SpcSignal.objects.filter(point__in=tail)
        )

    def test_stable_series_gets_no_tail_noise(self):
        rng = np.random.default_rng(78)
        test = qa_utils.create_test(name="output2")
        series = models.SpcSeries.objects.create(
            unit=self.unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{self.unit.pk}:{test.slug}:raw",
            name="output2",
            tier=models.SpcSeries.TIER_DAILY,
        )
        t = _aware(2026, 1, 1)
        for v in 5.0 + rng.normal(0, 0.05, 90):
            t += datetime.timedelta(hours=24)
            models.SpcPoint.objects.create(
                series=series,
                work_completed=t,
                value_raw=float(v),
                value_clean=float(v),
            )
        recompute_series(series)
        assert not series.signals.filter(noise_changed=True).exists()
