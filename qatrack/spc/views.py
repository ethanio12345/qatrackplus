"""SPC web views (design D4/D11; tasks 4.5, 6.0, 6.1, 6.1c).

* ``/spc/`` — series overview grouped by machine (task 6.0), gated to the
  ``qa.can_view_charts`` permission.
* ``/spc/series/<id>/`` — series chart with segments/limits/event markers,
  forecast band + crossing table, and "explain this step" deep links into
  the confirm dialog (task 6.1).
* ``/spc/events/<pk>/confirm/`` — the one-click confirmation dialog (4.5),
  gated to ``SPC_REVIEW_GROUPS``.

All SPC views set ``X-Frame-Options: SAMEORIGIN`` (task 6.1c) so a future
Homepage iframe tab stays possible without weakening the site-wide DENY.
"""

import datetime
import statistics

import numpy as np
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import (
    BooleanField,
    Case,
    Count,
    Exists,
    F,
    IntegerField,
    Max,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin

from qatrack.spc import charting, models
from qatrack.spc.engine import forecast as fc_engine
from qatrack.spc.services import events as events_service
from qatrack.spc.services import inference as inference_service
from qatrack.spc.services.inference import coincidence_scan, local_date

#: groups allowed to confirm/reject events when SPC_REVIEW_GROUPS is unset
DEFAULT_REVIEW_GROUPS = ("Physicist", "Admin")

TIER_FLOORS = {"daily": 10, "weekly": 6, "monthly": 5, "quarterly": 4}
OVERVIEW_PAGE_SIZE = 200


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


def user_can_view_charts(user):
    """Chart-view gate (task 6.0): superusers and ``qa.can_view_charts``."""
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.has_perm("qa.can_view_charts")


def _overview_queryset():
    """The annotated series registry behind the overview page.

    One query: open-segment state, latest signal outcome, noise-changed
    existence, filtered count, latest affecting event and forecast state all
    arrive as annotations so an 8k-series registry renders in pages.
    """
    seg = models.SpcSegment.objects.filter(series=OuterRef("pk")).order_by(
        "-valid_from"
    )
    sig = models.SpcSignal.objects.filter(series=OuterRef("pk")).order_by(
        "-work_completed", "-id"
    )
    ev = models.SpcEvent.objects.filter(affected_series=OuterRef("pk")).order_by(
        "-date"
    )
    fcst = models.SpcForecast.objects.filter(series=OuterRef("pk")).order_by("-as_of")
    floor = Case(
        When(tier="daily", then=Value(10)),
        When(tier="weekly", then=Value(6)),
        When(tier="monthly", then=Value(5)),
        When(tier="quarterly", then=Value(4)),
        default=Value(10),
        output_field=IntegerField(),
    )
    qs = (
        models.SpcSeries.objects.filter(enabled=True)
        .select_related("unit", "test")
        .annotate(
            floor=floor,
            seg_centre=Subquery(seg.values("centre")[:1]),
            seg_sigma=Subquery(seg.values("sigma_mr")[:1]),
            seg_n=Subquery(seg.values("n_points")[:1]),
            seg_mode=Subquery(seg.values("status")[:1]),
            latest_status=Subquery(sig.values("status")[:1]),
            noise_changed=Exists(
                models.SpcSignal.objects.filter(
                    series=OuterRef("pk"), noise_changed=True
                )
            ),
            filtered_count=Count(
                "points", filter=Q(points__filtered=True), distinct=True
            ),
            last_event=Subquery(ev.values("date")[:1]),
            forecast_state=Subquery(fcst.values("state")[:1]),
        )
    )
    return qs.annotate(
        settled=Case(
            When(seg_n__gte=F("floor"), then=True),
            default=False,
            output_field=BooleanField(),
        ),
        display_status=Case(
            When(
                Q(seg_n__isnull=True) | Q(seg_n__lt=F("floor")),
                then=Value("insufficient"),
            ),
            When(latest_status__isnull=True, then=Value("no_signal")),
            default=F("latest_status"),
        ),
    )


@login_required
@xframe_options_sameorigin
def overview(request):
    """Series overview grouped by machine, filterable, paginated (6.0)."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    series_qs = _overview_queryset()
    unit = request.GET.get("unit") or ""
    tier = request.GET.get("tier") or ""
    status = request.GET.get("status") or ""
    if unit:
        series_qs = series_qs.filter(unit__pk=unit)
    if tier:
        series_qs = series_qs.filter(tier=tier)
    if status:
        series_qs = series_qs.filter(display_status=status)

    paginator = Paginator(series_qs.order_by("unit__name", "name"), OVERVIEW_PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page"))

    context = {
        "page_obj": page,
        "units": models.SpcSeries.objects.filter(enabled=True)
        .values_list("unit__pk", "unit__name")
        .distinct()
        .order_by("unit__name"),
        "tiers": models.SpcSeries.TIERS,
        "status_choices": [
            ("ok", "ok"),
            ("warn", "warn"),
            ("action", "action"),
            ("insufficient", "insufficient"),
            ("no_signal", "no signal"),
        ],
        "unit": unit,
        "tier": tier,
        "status": status,
    }
    return render(request, "spc/overview.html", context)


def _forecast_band(series, last_date, row):
    """(dates, lo, median, hi) from the selected model, or None."""
    if row is None or not row.selection or not row.selection.get("method"):
        return None
    segment = series.segments.order_by("-valid_from").first()
    if segment is None:
        return None
    values = [
        v
        for v in segment.points.filter(filtered=False)
        .order_by("work_completed")
        .values_list("value_clean", flat=True)
        if v is not None
    ]
    try:
        candidate = fc_engine.refit_by_name(values, row.selection["method"])
        if candidate is None:
            return None
        paths = candidate.simulate(
            steps=30, n_paths=200, rng=np.random.default_rng(row.seed or 0)
        )
        dates = fc_engine.working_day_dates(last_date, 30)
        lo = np.quantile(paths, 0.1, axis=0)
        hi = np.quantile(paths, 0.9, axis=0)
        med = np.quantile(paths, 0.5, axis=0)
        return (dates, lo, med, hi)
    except Exception:  # noqa: BLE001 — a band must never break the page
        return None


@login_required
@xframe_options_sameorigin
def series_chart(request, pk):
    """Series chart + crossings + "explain this step" deep links (6.1)."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    series = get_object_or_404(models.SpcSeries, pk=pk)
    events = list(
        models.SpcEvent.objects.filter(
            affected_series=series, status=models.SpcEvent.STATUS_CONFIRMED
        )
        .order_by("date")
        .values_list("date", flat=True)[:12]
    )
    event_dates = [
        timezone.make_aware(datetime.datetime.combine(d, datetime.time.min))
        for d in events
    ]

    forecast_row = series.forecasts.order_by("-as_of").first()
    last_date = (
        series.points.order_by("-work_completed")
        .values_list("work_completed", flat=True)
        .first()
    )
    band = (
        _forecast_band(
            series,
            last_date.date() if last_date else timezone.localdate(),
            forecast_row,
        )
        if last_date
        else None
    )
    png_uri = charting.png_data_uri(
        charting.series_chart_png(series, events=event_dates, band=band)
    )

    candidates = list(
        models.SpcEvent.objects.filter(
            affected_series=series, status=models.SpcEvent.STATUS_CANDIDATE
        ).order_by("-date")[:8]
    )
    crossings = (forecast_row.levels or {}) if forecast_row else {}

    context = {
        "series": series,
        "png_uri": png_uri,
        "forecast": forecast_row,
        "crossings": crossings,
        "candidates": candidates,
    }
    return render(request, "spc/series_chart.html", context)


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
@xframe_options_sameorigin
def weekly_review(request):
    """Weekly physics review (task 6.2 / design D7): red/amber table, ranked
    candidates with coincidences in age buckets (the first-recompute backlog
    is large — bulk dismiss keeps day one usable), noise-changed signals,
    filtered-value summaries and the fleet heatmap. Gated to
    ``SPC_REVIEW_GROUPS``."""
    if not user_is_reviewer(request.user):
        return HttpResponseForbidden("SPC review access required.")

    if request.method == "POST" and request.POST.get("action") == "dismiss":
        pks = [int(pk) for pk in request.POST.getlist("pks")]
        dismissed = 0
        for pk in pks:
            event = models.SpcEvent.objects.filter(
                pk=pk, status=models.SpcEvent.STATUS_CANDIDATE
            ).first()
            if event is not None:
                events_service.reject_event(
                    event, request.user, note="Bulk dismissed from weekly review."
                )
                dismissed += 1
        messages.success(request, "Dismissed %d candidate(s)." % dismissed)
        return redirect("spc:review")

    # red/amber: latest forecast row per series (others are history)
    red_amber, seen = [], set()
    for row in (
        models.SpcForecast.objects.filter(
            state__in=(
                models.SpcForecast.STATE_RED,
                models.SpcForecast.STATE_AMBER,
            )
        )
        .select_related("series", "series__unit")
        .order_by("series_id", "-as_of")
    ):
        if row.series_id not in seen:
            seen.add(row.series_id)
            red_amber.append(row)

    # ranked candidates in age buckets (this week / this month / older)
    candidates = list(
        models.SpcEvent.objects.filter(
            status=models.SpcEvent.STATUS_CANDIDATE,
            source=models.SpcEvent.SOURCE_INFERRED,
        )
        .select_related("unit")
        .order_by("-date")[:50]
    )
    ranked = inference_service.rank_candidates(candidates)
    today = timezone.localdate()
    buckets = [
        ("this week", [], today - datetime.timedelta(days=7)),
        ("this month", [], today - datetime.timedelta(days=30)),
        ("older", [], None),
    ]
    for ctx in ranked:
        if ctx["event"].date >= buckets[0][2]:
            buckets[0][1].append(ctx)
        elif ctx["event"].date >= buckets[1][2]:
            buckets[1][1].append(ctx)
        else:
            buckets[2][1].append(ctx)

    # noise-changed series (current flag on any stored signal)
    noise_changed = list(
        models.SpcSeries.objects.filter(
            enabled=True,
            signals__noise_changed=True,
        )
        .distinct()
        .select_related("unit")[:40]
    )

    # filtered-value summary per unit
    filtered_summary = list(
        models.SpcPoint.objects.filter(filtered=True)
        .values("series__unit__name", "series__unit__pk")
        .annotate(n=Count("id"))
        .order_by("-n")[:20]
    )

    # fleet heatmap: latest FleetStat row per metric family
    heatmap = []
    latest = models.FleetStat.objects.values("metric_family").annotate(
        latest=Max("date")
    )
    for entry in latest:
        stat = models.FleetStat.objects.filter(
            metric_family=entry["metric_family"], date=entry["latest"]
        ).first()
        if stat is not None:
            heatmap.append(stat)
    heatmap.sort(key=lambda s: -max((abs(z) for z in s.deviations.values()), default=0))

    context = {
        "red_amber": red_amber,
        "buckets": buckets,
        "noise_changed": noise_changed,
        "filtered_summary": filtered_summary,
        "heatmap": heatmap,
    }
    return render(request, "spc/review.html", context)


@login_required
@xframe_options_sameorigin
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
