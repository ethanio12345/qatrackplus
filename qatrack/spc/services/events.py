"""Event service operations: confirm/label/reject/manual/undo (D4 / task 4.4).

Every operation keeps the audit trail (who/when) and ends with a recompute of
the affected series, so segments, signal state and alarms are rebuilt under
the event's new meaning:

* **confirm** — closes ticked segments at the event date (the boundary is
  enforced by the recompute driver via confirmed events), resets signal state
  (rebuild), stores the adjustment amount, and for calibration/service labels
  creates/links a ``service_log.ServiceEvent`` with seeded ServiceType and
  UnitServiceArea rows. Forecasts are recomputed in Phase 5.
* **label** — retypes a candidate (machine_calibration / planned_service /
  component_replaced / epid_calibration / data_error / unknown).
* **reject** — the step was seen and dismissed; no boundary, no recompute.
* **manual/retroactive entry** — a confirmed event for an arbitrary past date.
* **undo** — voids the event (audit trail kept), voids the linked service
  event (``is_active=False``, never deleted), merges segments and recomputes.

Special case: **data_error** excludes the affected series' points on the
event date (``SpcPoint.filtered``) *without* creating a segment boundary;
undo un-filters exactly those points.
"""

import datetime
import logging

from django.db.models import F
from django.utils import timezone

from qatrack.service_log.models import (
    ServiceArea,
    ServiceEvent,
    ServiceEventStatus,
    ServiceType,
    UnitServiceArea,
)
from qatrack.spc import models
from qatrack.spc.services.recompute import recompute_series

logger = logging.getLogger("qatrack")

#: labels whose confirmation is backed by a service-log record
SERVICE_TYPE_BY_LABEL = {
    models.SpcEvent.TYPE_MACHINE_CALIBRATION: "Calibration",
    models.SpcEvent.TYPE_PLANNED_SERVICE: "Planned service",
    models.SpcEvent.TYPE_COMPONENT_REPLACED: "Component replaced",
}
SERVICE_COMPLETE_STATUS = "Service Complete"
ACCELERATOR_AREA = "Accelerator"
FALLBACK_AREA = "Misc."


def ensure_service_types():
    """Seed the ServiceType rows backing the confirm dialog (idempotent)."""
    return {
        label: ServiceType.objects.get_or_create(
            name=name, defaults={"is_active": True}
        )[0]
        for label, name in SERVICE_TYPE_BY_LABEL.items()
    }


def ensure_unit_service_area(unit):
    """Return a UnitServiceArea for ``unit``, seeding one if none exists."""
    existing = UnitServiceArea.objects.filter(unit=unit).first()
    if existing is not None:
        return existing
    linac_types = {"TrueBeam", "Treatment LINAC", "Clinac", "Elekta", "Siemens"}
    area_name = ACCELERATOR_AREA
    if (unit.type is None or unit.type.name not in linac_types) and not (
        unit.name.startswith("LA") or unit.name.startswith(("Coast", "Outback"))
    ):
        area_name = FALLBACK_AREA
    area = ServiceArea.objects.get_or_create(name=area_name)[0]
    return UnitServiceArea.objects.get_or_create(unit=unit, service_area=area)[0]


def _service_status():
    """The status for retrospective SPC service records: 'Service Complete'."""
    status, _created = ServiceEventStatus.objects.get_or_create(
        name=SERVICE_COMPLETE_STATUS,
        defaults={
            "is_default": False,
            "is_review_required": False,
            "rts_qa_must_be_reviewed": False,
        },
    )
    return status


def _service_datetime(event):
    naive = datetime.datetime.combine(event.date, datetime.time(12, 0))
    return timezone.make_aware(naive)


def label_event(event, new_type, note=""):
    """Retype a (usually candidate) event. Confirmed events are locked —
    relabelling a confirmed event would desynchronise its applied effects
    (a confirmed calibration boundary must not become an "exclusion")."""
    if event.status != models.SpcEvent.STATUS_CANDIDATE:
        raise ValueError(
            "Only candidate events can be relabelled (event #%s is %s)"
            % (event.pk, event.status)
        )
    event.type = new_type
    if note:
        event.note = f"{event.note}\n{note}".strip()
    event.save()
    return event


def confirm_event(
    event,
    user,
    series_pks=None,
    adjustment=None,
    note="",
    create_service_event=True,
    recompute=True,
):
    """Confirm an event and apply its effects to the affected series.

    ``series_pks`` replaces the affected-series M2M ("ticked" series from the
    confirm dialog); when omitted the existing M2M stands (machine-wide
    scanner events keep applying to the whole unit). Returns the event.
    """
    if series_pks is not None:
        event.affected_series.set(series_pks)
    event.status = models.SpcEvent.STATUS_CONFIRMED
    event.confirmed_by = user
    event.confirmed_at = timezone.now()
    if adjustment is not None:
        event.adjustment_amount = adjustment
    if note:
        event.note = f"{event.note}\n{note}".strip() if event.note else note

    affected = list(event.affected_series.all())

    if event.type == models.SpcEvent.TYPE_DATA_ERROR:
        # exclusion, not boundary: hide the points on the event date
        _exclude_points(event, affected)
        if create_service_event:
            event.service_event = None  # a data error is not a machine service
    elif create_service_event and event.type in SERVICE_TYPE_BY_LABEL:
        if event.service_event is None:
            event.service_event = _create_service_event(event, user)

    event.save()

    if recompute:
        for series in affected:
            recompute_series(series)
    return event


def reject_event(event, user=None, note=""):
    """Mark a candidate as seen-and-dismissed (no boundary, no recompute)."""
    event.status = models.SpcEvent.STATUS_REJECTED
    if note:
        event.note = f"{event.note}\n{note}".strip() if event.note else note
    if user is not None:
        event.confirmed_by = user
        event.confirmed_at = timezone.now()
    event.save()
    return event


def add_manual_event(
    unit,
    date,
    event_type,
    series_pks=None,
    user=None,
    adjustment=None,
    note="",
    create_service_event=False,
):
    """Create a confirmed event for an arbitrary (retroactive) date."""
    event = models.SpcEvent.objects.create(
        unit=unit,
        date=date,
        type=event_type,
        source=models.SpcEvent.SOURCE_MANUAL,
        status=models.SpcEvent.STATUS_CANDIDATE,
        note=note,
    )
    if series_pks:
        event.affected_series.set(series_pks)
    return confirm_event(
        event,
        user,
        adjustment=adjustment,
        create_service_event=create_service_event,
    )


def void_event(event, user=None):
    """Undo: void the event + linked service event, then recompute (merge)."""
    event.status = models.SpcEvent.STATUS_VOID
    event.voided_at = timezone.now()
    if user is not None:
        event.voided_by = user
    event.save()  # note kept intact: the audit trail survives the undo

    if event.service_event is not None:
        # void, never delete: the service-log audit trail survives
        event.service_event.set_inactive()

    if event.type == models.SpcEvent.TYPE_DATA_ERROR:
        _restore_points(event)

    affected = list(event.affected_series.all())
    for series in affected:
        recompute_series(series)
    return event


def _exclude_points(event, series_list):
    """Mark the affected series' points on the event date as excluded.

    ``value_clean`` is nulled (the raw value is kept for undo) — the recompute
    driver reads ``value_clean`` only, so this is what actually removes the
    points from segmentation/baselines/monitoring without creating a boundary.
    """
    for series in series_list:
        series.points.filter(work_completed__date=event.date).update(
            filtered=True,
            filter_reason=f"data_error (event {event.pk})",
            value_clean=None,
        )


def _restore_points(event):
    """Undo a data_error: un-exclude exactly the points it excluded."""
    for series in event.affected_series.all():
        series.points.filter(
            filtered=True, filter_reason=f"data_error (event {event.pk})"
        ).update(filtered=False, filter_reason="", value_clean=F("value_raw"))


def _create_service_event(event, user):
    service_types = ensure_service_types()
    status = _service_status()
    return ServiceEvent.objects.create(
        unit_service_area=ensure_unit_service_area(event.unit),
        service_type=service_types[event.type],
        service_status=status,
        user_created_by=user,
        datetime_created=timezone.now(),
        datetime_service=_service_datetime(event),
        problem_description=(
            event.note
            or f"SPC-detected {event.get_type_display().lower()} on "
            f"{event.date} (event #{event.pk})"
        ),
        work_description=f"Linked from SPC event #{event.pk}",
        is_review_required=False,
    )
