"""SPC web views: event confirmation dialog (design D4 UX / task 4.5).

One dialog reachable from every surface (weekly review row, chart marker,
notification deep link): pre-filled date/unit/affected series/suggested
magnitude, a label select, and confirm/reject actions. Gated to the
``SPC_REVIEW_GROUPS`` setting (default: Physicist + Admin).
"""

import datetime
import statistics

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from qatrack.spc import models
from qatrack.spc.services import events as events_service
from qatrack.spc.services.inference import coincidence_scan, local_date

#: groups allowed to confirm/reject events when SPC_REVIEW_GROUPS is unset
DEFAULT_REVIEW_GROUPS = ("Physicist", "Admin")


def review_group_names():
    return tuple(getattr(settings, "SPC_REVIEW_GROUPS", DEFAULT_REVIEW_GROUPS))


def user_is_reviewer(user):
    """Review gate: superusers and members of the review groups (by name,
    case-insensitively so 'physicists'/'Physicists' both work)."""
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    allowed = {name.lower() for name in review_group_names()}
    return any(group.name.lower() in allowed for group in user.groups.all())


def _series_delta(series, event):
    """Suggested signed centre change for one series at the event date.

    With a boundary already present (PELT-detected or previously confirmed)
    it is the segment-centre delta; for an open candidate it is the median
    of the clean points after the date minus the median before it.
    """
    segments = list(series.segments.order_by("valid_from"))
    for seg in segments:
        if local_date(seg.valid_from) != event.date:
            continue
        prev = [s for s in segments if s.valid_from < seg.valid_from]
        if prev and seg.centre is not None and prev[-1].centre is not None:
            return seg.centre - prev[-1].centre

    start = timezone.make_aware(
        datetime.datetime(event.date.year, event.date.month, event.date.day)
    )
    before = [
        v
        for v in series.points.filter(work_completed__lt=start, filtered=False)
        .order_by("-work_completed")
        .values_list("value_clean", flat=True)[:20]
        if v is not None
    ]
    after = [
        v
        for v in series.points.filter(work_completed__gte=start, filtered=False)
        .order_by("work_completed")
        .values_list("value_clean", flat=True)[:20]
        if v is not None
    ]
    if before and after:
        return statistics.median(after) - statistics.median(before)
    return None


def _series_deltas(event):
    """[(series, suggested centre delta)] for the pre-filled magnitude."""
    return [
        (series, _series_delta(series, event))
        for series in event.affected_series.all().order_by("name")
    ]


@login_required
def event_confirm(request, pk):
    """GET: pre-filled dialog. POST: confirm or reject, then recompute."""
    event = get_object_or_404(models.SpcEvent, pk=pk)
    if not user_is_reviewer(request.user):
        return HttpResponseForbidden("SPC review access required.")

    if request.method == "POST":
        note = (request.POST.get("note") or "").strip()
        if request.POST.get("action") == "reject":
            events_service.reject_event(event, request.user, note=note)
            messages.success(request, "Event #%s rejected." % event.pk)
        else:
            series_pks = [int(pk) for pk in request.POST.getlist("series")]
            if not series_pks:
                # an unscoped inferred/manual event would apply to nothing
                # (machine-wide is reserved for imported scanner events)
                messages.error(
                    request,
                    "Tick at least one affected series — an event with no "
                    "series ticked would have no effect.",
                )
                return redirect("spc:event-confirm", pk=event.pk)
            label = request.POST.get("type") or event.type
            if label != event.type:
                events_service.label_event(event, label)
            series_pks = [int(pk) for pk in request.POST.getlist("series")]
            adjustment = (request.POST.get("adjustment") or "").strip()
            # calibration/service/component labels always log a service event;
            # the checkbox additionally requests one for any other label
            create_service_event = (
                request.POST.get("service_log") == "on"
                or label in events_service.SERVICE_TYPE_BY_LABEL
            )
            events_service.confirm_event(
                event,
                request.user,
                series_pks=series_pks,
                adjustment=float(adjustment) if adjustment else None,
                note=note,
                create_service_event=create_service_event,
            )
            messages.success(
                request,
                "Event #%s confirmed — affected series recomputed." % event.pk,
            )
        return redirect("spc:event-confirm", pk=event.pk)

    series_rows = _series_deltas(event)
    deltas = [abs(d) for _s, d in series_rows if d is not None]
    context = {
        "event": event,
        "series_rows": series_rows,
        "suggested_magnitude": max(deltas) if deltas else None,
        "coincidences": coincidence_scan(event.unit, event.date),
        "types": models.SpcEvent.TYPES,
        "service_labels": sorted(events_service.SERVICE_TYPE_BY_LABEL),
    }
    return render(request, "spc/event_confirm.html", context)
