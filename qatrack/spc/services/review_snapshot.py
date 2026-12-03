"""Weekly review snapshot (change spc-engine, task 7.4).

The Mon 06:30 schedule renders the SAME context the review view shows into
``pdf/spc_review_snapshot.html``; the 04:00 ``mirror_artifacts.sh`` cron
carries it to the physics drive. One source of truth: the view and the
snapshot both call :func:`review_context`.
"""

import logging
import os
from collections import namedtuple

from django.db.models import Count, Max, Q
from django.utils import timezone

from qatrack.spc import models, scope
from qatrack.spc.services import inference as inference_service

logger = logging.getLogger("qatrack")

Bucket = namedtuple("Bucket", ["label", "contexts", "cutoff"])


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

    return {
        "red_amber": red_amber,
        "buckets": buckets,
        "noise_changed": noise_changed,
        "filtered_summary": filtered_summary,
        "heatmap": heatmap,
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
