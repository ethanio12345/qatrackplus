"""Event service operation tests (change spc-engine 4.4).

Covers confirm (each label's effects incl. ServiceEvent linking), label,
reject, manual/retroactive entry, data_error exclusion without a boundary,
and undo (void event + void linked service event + merged segments).
"""

import datetime

from django.test import TestCase
from django.utils import timezone

from qatrack.accounts.tests import utils as accounts_utils
from qatrack.qa.tests import utils as qa_utils
from qatrack.service_log.models import ServiceEvent
from qatrack.spc import models
from qatrack.spc.services import events
from qatrack.spc.services.recompute import recompute_series


def _aware(y, m, d, hour=9):
    return timezone.make_aware(datetime.datetime(y, m, d, hour, 0))


def _seed_series(unit, name="output"):
    """Series with a subtle step PELT will NOT detect (0.4 on σ≈0.05):
    boundaries only exist when the event machinery enforces them."""
    import numpy as np

    rng = np.random.default_rng(44)
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=models.SpcSeries.TIER_DAILY,
    )
    values = list(10.0 + rng.normal(0, 0.05, 30)) + list(
        10.02 + rng.normal(0, 0.05, 30)
    )  # a 0.4σ step: real but far below PELT's detection floor — only a
    # confirmed event boundary can produce the second segment
    t = _aware(2026, 1, 1)
    for v in values:
        t += datetime.timedelta(hours=24)
        models.SpcPoint.objects.create(
            series=series,
            work_completed=t,
            value_raw=v,
            value_clean=v,
        )
    return series


class EventsTestBase(TestCase):
    def setUp(self):
        self.unit = qa_utils.create_unit(name="LA524")
        self.user = accounts_utils.create_user(uname="physicist")
        self.series = _seed_series(self.unit)


class TestServiceSeeds(EventsTestBase):
    def test_service_types_seeded_idempotent(self):
        first = events.ensure_service_types()
        again = events.ensure_service_types()
        assert set(first) == {
            models.SpcEvent.TYPE_MACHINE_CALIBRATION,
            models.SpcEvent.TYPE_PLANNED_SERVICE,
            models.SpcEvent.TYPE_COMPONENT_REPLACED,
        }
        for label, st in again.items():
            assert st.pk == first[label].pk
        assert ServiceEvent.all_objects.count() == 0

    def test_unit_service_area_seeded(self):
        usa = events.ensure_unit_service_area(self.unit)
        again = events.ensure_unit_service_area(self.unit)
        assert again.pk == usa.pk
        assert usa.unit == self.unit


class TestConfirm(EventsTestBase):
    def _event(self, event_type, date=datetime.date(2026, 1, 31)):
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=date,
            type=event_type,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
            note="step detected",
        )
        event.affected_series.set([self.series])
        return event

    def test_confirm_enforces_boundary_and_records_audit(self):
        recompute_series(self.series)
        assert self.series.segments.count() == 1  # subtle step undetected by PELT

        event = self._event(models.SpcEvent.TYPE_MACHINE_CALIBRATION)
        events.confirm_event(event, self.user, adjustment=0.4)

        assert event.status == models.SpcEvent.STATUS_CONFIRMED
        assert event.confirmed_by == self.user
        assert event.confirmed_at is not None
        assert event.adjustment_amount == 0.4
        # the confirmed event is now a hard boundary: two segments
        assert self.series.segments.count() == 2
        assert (
            self.series.segments.last().centre and self.series.segments.first().centre
        )

    def test_confirm_machine_calibration_creates_service_event(self):
        event = self._event(models.SpcEvent.TYPE_MACHINE_CALIBRATION)
        events.confirm_event(event, self.user)
        assert event.service_event is not None
        se = event.service_event
        assert se.service_type.name == "Calibration"
        assert se.service_status.name == "Service Complete"
        assert se.unit_service_area.unit == self.unit
        assert se.user_created_by == self.user
        assert se.is_active is True
        assert se.datetime_service.date() == event.date

    def test_confirm_planned_service_creates_service_event(self):
        event = self._event(models.SpcEvent.TYPE_PLANNED_SERVICE)
        events.confirm_event(event, self.user)
        assert event.service_event.service_type.name == "Planned service"

    def test_confirm_component_replaced_creates_service_event(self):
        event = self._event(models.SpcEvent.TYPE_COMPONENT_REPLACED)
        events.confirm_event(event, self.user)
        assert event.service_event.service_type.name == "Component replaced"

    def test_confirm_unknown_creates_no_service_event(self):
        event = self._event(models.SpcEvent.TYPE_UNKNOWN)
        events.confirm_event(event, self.user)
        assert event.service_event is None
        assert ServiceEvent.all_objects.count() == 0

    def test_confirm_is_idempotent_one_service_event(self):
        event = self._event(models.SpcEvent.TYPE_MACHINE_CALIBRATION)
        events.confirm_event(event, self.user)
        events.confirm_event(event, self.user)  # second call is a no-op link
        assert ServiceEvent.all_objects.count() == 1

    def test_rescoping_series_recomputes_each(self):
        other = _seed_series(self.unit, name="flatness")
        recompute_series(self.series)  # baseline: one undivided segment
        assert self.series.segments.count() == 1
        event = self._event(models.SpcEvent.TYPE_MACHINE_CALIBRATION)
        events.confirm_event(event, self.user, series_pks=[other.pk])
        assert list(event.affected_series.values_list("pk", flat=True)) == [other.pk]
        assert other.segments.count() == 2
        assert self.series.segments.count() == 1  # untouched by the rescope


class TestDataError(EventsTestBase):
    def test_data_error_excludes_without_boundary(self):
        recompute_series(self.series)
        n_before = self.series.segments.count()
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=_aware(2026, 1, 10).date(),
            type=models.SpcEvent.TYPE_DATA_ERROR,
            source=models.SpcEvent.SOURCE_MANUAL,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        event.affected_series.set([self.series])
        events.confirm_event(event, self.user)

        excluded = self.series.points.filter(
            filtered=True, filter_reason__startswith="data_error"
        )
        assert excluded.count() == 1  # one point that day
        assert excluded.first().value_clean is None  # A1: out of the statistics
        assert excluded.first().value_raw is not None  # raw kept for undo
        assert self.series.segments.count() == n_before  # NO boundary created

    def test_undo_data_error_unfilters(self):
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=_aware(2026, 1, 10).date(),
            type=models.SpcEvent.TYPE_DATA_ERROR,
            source=models.SpcEvent.SOURCE_MANUAL,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        event.affected_series.set([self.series])
        events.confirm_event(event, self.user)
        events.void_event(event, self.user)
        assert (
            self.series.points.filter(
                filtered=True, filter_reason__startswith="data_error"
            ).count()
            == 0
        )
        # value_clean restored from value_raw (A1)
        assert (
            not self.series.points.exclude(filtered=True)
            .filter(value_clean__isnull=True)
            .exists()
        )


class TestUndo(EventsTestBase):
    def test_undo_voids_service_event_and_merges_segments(self):
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 1, 31),
            type=models.SpcEvent.TYPE_MACHINE_CALIBRATION,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        event.affected_series.set([self.series])
        events.confirm_event(event, self.user)
        assert self.series.segments.count() == 2
        se = event.service_event

        events.void_event(event, self.user)
        assert event.status == models.SpcEvent.STATUS_VOID
        assert event.voided_at is not None
        se.refresh_from_db()
        assert se.is_active is False  # voided, not deleted
        assert ServiceEvent.objects.count() == 0  # gone from the active manager
        assert ServiceEvent.all_objects.count() == 1  # audit trail kept
        # segments merged back: boundary released
        assert self.series.segments.count() == 1

    def test_undo_releases_boundary_for_reinference(self):
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 1, 31),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        event.affected_series.set([self.series])
        events.confirm_event(event, self.user)
        events.void_event(event, self.user)
        # recompute with the event voided: single segment again
        recompute_series(self.series)
        assert self.series.segments.count() == 1


class TestLabelRejectManual(EventsTestBase):
    def test_label_updates_type(self):
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 1, 31),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        events.label_event(event, models.SpcEvent.TYPE_EPID_CALIBRATION)
        event.refresh_from_db()
        assert event.type == models.SpcEvent.TYPE_EPID_CALIBRATION

    def test_reject_does_not_enforce_boundary(self):
        event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 1, 31),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        event.affected_series.set([self.series])
        events.reject_event(event, self.user, note="drift, not a step")
        assert event.status == models.SpcEvent.STATUS_REJECTED
        recompute_series(self.series)
        assert self.series.segments.count() == 1

    def test_manual_retroactive_entry(self):
        event = events.add_manual_event(
            self.unit,
            datetime.date(2026, 1, 15),
            models.SpcEvent.TYPE_PLANNED_SERVICE,
            series_pks=[self.series.pk],
            user=self.user,
            note="photon chamber replaced mid-month",
        )
        assert event.source == models.SpcEvent.SOURCE_MANUAL
        assert event.status == models.SpcEvent.STATUS_CONFIRMED
        assert event.confirmed_by == self.user
        assert self.series.segments.count() == 2
        assert self.series.segments.filter(
            valid_from__date=datetime.date(2026, 1, 15)
        ).exists()  # boundary at first point >= event date
