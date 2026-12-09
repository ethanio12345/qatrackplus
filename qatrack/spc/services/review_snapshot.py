"""Weekly review snapshot (change spc-engine, task 7.4).

The Mon 06:30 schedule renders the SAME context the review view shows into
``pdf/spc_review_snapshot.html``; the 04:00 ``mirror_artifacts.sh`` cron
carries it to the physics drive. One source of truth: the view and the
snapshot both call :func:`review_context`.
"""

import logging
import os
from collections import namedtuple

from django.core.cache import cache
from django.db.models import Count, Max, Q
from django.utils import timezone

from qatrack.spc import models, scope
from qatrack.spc.services import inference as inference_service
from qatrack.spc.services.clinical import (
    STATE_AMBER,
    STATE_RED,
    classify_acuity,
    clinical_statuses,
)
from qatrack.spc.services.lanes import lane_series_pks

logger = logging.getLogger("qatrack")

Bucket = namedtuple("Bucket", ["label", "contexts", "cutoff"])

#: cache key/TTL for the clinical-lane data-coverage summary (task 2.9) —
#: the registry-wide aggregates are cheap but not free; one build/hour
COVERAGE_CACHE_KEY = "spc_review_coverage"
COVERAGE_CACHE_TTL = 60 * 60


def lane_coverage_summary(lane="clinical"):
    """Clinical-lane data-coverage summary (task 2.9, D12 aggregates).

    ``{"series", "gapped", "missing"}``: enabled raw series in the lane,
    how many hold at least one unanalysed reading, and how many readings
    are unanalysed — from the same registry-wide COUNT pair the nightly
    catch-up trigger uses (never a per-series anti-join). Cached one hour.
    """
    cached = cache.get(COVERAGE_CACHE_KEY)
    if cached is not None:
        return cached
    from qatrack.qa import models as qa_models

    lane_pks = set(lane_series_pks(lane))
    summary = {
        "lane": lane,
        "series": len(lane_pks),
        "gapped": 0,
        "missing": 0,
    }
    if lane_pks:
        instance_counts = {
            (r["unit_test_info__unit_id"], r["unit_test_info__test_id"]): r["n"]
            for r in (
                qa_models.TestInstance.objects.filter(
                    value__isnull=False,
                    skipped=False,
                    unit_test_info__isnull=False,
                    test_list_instance__isnull=False,
                )
                .values("unit_test_info__unit_id", "unit_test_info__test_id")
                .annotate(n=Count("id"))
            )
        }
        point_counts = {}
        for r in (
            models.SpcPoint.objects.filter(
                series_id__in=lane_pks, series__test__isnull=False
            )
            .values("series__unit_id", "series__test_id")
            .annotate(n=Count("id"))
        ):
            point_counts[(r["series__unit_id"], r["series__test_id"])] = r["n"]
        gapped_pairs = {
            key
            for key, n in instance_counts.items()
            if key in point_counts and n > point_counts[key]
        }
        summary["gapped"] = len(gapped_pairs)
        summary["missing"] = sum(
            instance_counts[key] - point_counts[key] for key in gapped_pairs
        )
    cache.set(COVERAGE_CACHE_KEY, summary, COVERAGE_CACHE_TTL)
    return summary


def _clinical_flag_rows(class_q_unit):
    """Clinical red/amber rows for the weekly review (task 2.9).

    Clinical lane only, class-scoped; each row carries state, source,
    warning-range duration, trend glyph state (latest forecast row),
    as-of date, trailing-90-day flag count and the stale marker.
    """
    from django.db.models import OuterRef, Subquery

    series_qs = (
        models.SpcSeries.objects.filter(
            enabled=True, pk__in=lane_series_pks("clinical")
        )
        .filter(scope.hidden_units_q())
        .filter(class_q_unit)
        .select_related("unit")
    )
    latest_fc = models.SpcForecast.objects.filter(series=OuterRef("pk")).order_by(
        "-as_of"
    )
    rows = list(series_qs.annotate(trend_state=Subquery(latest_fc.values("state")[:1])))
    statuses = clinical_statuses(rows)
    out = []
    for row in rows:
        st = statuses.get(row.pk)
        if st is None or st.state not in (STATE_RED, STATE_AMBER):
            continue
        out.append(
            {
                "series": row,
                "state": st.state,
                "source": st.source,
                "duration": st.duration_sessions,
                "as_of": st.as_of,
                "flags": st.flags_90d,
                "stale": st.stale,
                "trend": row.trend_state,
            }
        )
    rank = {STATE_RED: 0, STATE_AMBER: 1}
    out.sort(key=lambda r: (rank.get(r["state"], 9), r["series"].unit.name))
    return out


def review_context(class_unit_types=None):
    """Everything the weekly review page (and its snapshot) renders.

    ``class_unit_types`` scopes the sections to one equipment class (the
    review page's class tabs); None renders across all classes. Hidden units
    (decommissioned / fixtures) are always excluded — presentation only.
    """
    class_unit_types = class_unit_types or None
    class_q_unit = Q()  # models with a direct unit FK (SpcSeries, SpcEvent)
    class_q_series = Q()  # models reaching the unit through series
    if class_unit_types:
        class_q_unit &= Q(unit__type__name__in=class_unit_types)
        class_q_series &= Q(series__unit__type__name__in=class_unit_types)

    # red/amber: latest forecast row per series (others are history)
    red_amber, seen = [], set()
    for row in (
        models.SpcForecast.objects.filter(
            state__in=(
                models.SpcForecast.STATE_RED,
                models.SpcForecast.STATE_AMBER,
            ),
            series__enabled=True,
        )
        .filter(scope.hidden_units_q("series__"))
        .filter(class_q_series)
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
        .filter(scope.hidden_units_q())
        .filter(class_q_unit)
        .select_related("unit")
        .order_by("-date")[:50]
    )
    ranked = inference_service.rank_candidates(candidates)
    today = timezone.localdate()
    buckets = [
        Bucket("this week", [], today - timezone.timedelta(days=7)),
        Bucket("this month", [], today - timezone.timedelta(days=30)),
        Bucket("older", [], None),
    ]
    for ctx in ranked:
        if ctx["event"].date >= buckets[0].cutoff:
            buckets[0].contexts.append(ctx)
        elif ctx["event"].date >= buckets[1].cutoff:
            buckets[1].contexts.append(ctx)
        else:
            buckets[2].contexts.append(ctx)

    # noise-changed series (current flag on any stored signal)
    noise_changed = list(
        models.SpcSeries.objects.filter(
            enabled=True,
            signals__noise_changed=True,
        )
        .filter(scope.hidden_units_q())
        .filter(class_q_unit)
        .distinct()
        .select_related("unit")[:40]
    )

    # filtered-value summary per unit
    filtered_summary = list(
        models.SpcPoint.objects.filter(filtered=True)
        .filter(scope.hidden_units_q("series__"))
        .filter(class_q_series)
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

    # triage split (spc-triage-recalibration D2): acute red/amber stays in
    # the headline; chronic (held flat beyond the acute window) moves to the
    # band-problem queue. Forecast rows whose series carry no clinical
    # status are pure trend alerts — acute by definition.
    clinical_st = clinical_statuses([r.series for r in red_amber])
    chronic = []
    headline = []
    for row in red_amber:
        st = clinical_st.get(row.series_id)
        acuity = classify_acuity(st, row.state) if st is not None else "acute"
        (chronic if acuity == "chronic" else headline).append(row)

    return {
        "red_amber": headline,
        "chronic_band_problems": chronic,
        "buckets": buckets,
        "noise_changed": noise_changed,
        "filtered_summary": filtered_summary,
        "heatmap": heatmap,
        "clinical_flags": _clinical_flag_rows(class_q_unit),
        "coverage": lane_coverage_summary("clinical"),
    }


def write_snapshot(out_dir):
    """Render the review snapshot HTML into ``out_dir``; returns the path."""
    from django.template.loader import render_to_string

    context = review_context()
    context["snapshot_generated"] = timezone.now()
    html = render_to_string("spc/review.html", context)
    path = os.path.join(out_dir, "spc_review_snapshot.html")
    with open(path, "w") as f:
        f.write(html)
    logger.info("SPC review snapshot written to %s", path)
    return path
