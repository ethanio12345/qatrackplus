"""Fleet deviation statistics (change spc-engine, D7 / tasks 5.5 + 6.3).

Geometry-only cross-machine comparison: for each fleet-eligible metric
family and date, the fleet's values (one series per active TrueBeam) are
summarised by a robust median and MAD, and each machine's deviation is
expressed in MAD units — with six machines this is presented as ranking
rather than significance (design D7). Renders the fleet heatmap (6.3).
"""

import datetime
import logging
from collections import defaultdict

import numpy as np
from django.utils import timezone

from qatrack.spc import models

logger = logging.getLogger("qatrack")

FLEET_WINDOW_DAYS = 30


def _robust_center_spread(values):
    """(median, MAD) — None/None for fewer than 3 machines (no ranking)."""
    arr = np.asarray([v for v in values if v is not None], dtype=float)
    if arr.size < 3:
        return None, None
    median = float(np.median(arr))
    mad = float(np.median(np.abs(arr - median)))
    return median, mad


def refresh_fleet_stats(days=FLEET_WINDOW_DAYS, end_date=None):
    """Recompute FleetStat rows for the recent window (default 30 days).

    Groups clean, unfiltered points of fleet-eligible series by
    (metric_family, work_completed date); the fleet median/MAD per
    group are stored along with each unit's deviation in MAD units.
    Idempotent: existing rows for the window are updated in place.
    Returns ``{"families": n, "rows": n}``.
    """
    end = end_date or timezone.localdate()
    start = end - datetime.timedelta(days=days)

    series = list(
        models.SpcSeries.objects.filter(enabled=True, fleet_eligible=True)
        .exclude(metric_family="")
        .select_related("unit")
    )
    if not series:
        return {"families": 0, "rows": 0}

    by_family_date = defaultdict(dict)  # {(family, date): {unit_number: value}}
    point_qs = models.SpcPoint.objects.filter(
        series__in=[s.id for s in series],
        filtered=False,
        work_completed__gte=start,
        work_completed__lt=end + datetime.timedelta(days=1),
        value_clean__isnull=False,
    ).values_list("series_id", "work_completed", "value_clean")
    series_by_id = {s.id: s for s in series}
    for sid, wc, value in point_qs:
        s = series_by_id[sid]
        # one value per unit per family-date: last write wins (multiple
        # sessions a day are rare for geometry metrics)
        by_family_date[(s.metric_family, wc.date())][s.unit.number] = float(value)

    rows = 0
    for (family, date), per_unit in by_family_date.items():
        units = sorted(per_unit)
        median, mad = _robust_center_spread([per_unit[u] for u in units])
        deviations = {}
        if mad and mad > 0:
            deviations = {str(u): round((per_unit[u] - median) / mad, 3) for u in units}
        stat, _created = models.FleetStat.objects.update_or_create(
            metric_family=family,
            date=date,
            defaults={
                "median": median,
                "mad": mad,
                "deviations": deviations,
            },
        )
        rows += 1
    logger.info(
        "SPC fleet stats: %d family-date rows over %d families, %dd window",
        rows,
        len({f for f, _d in by_family_date}),
        days,
    )
    return {"families": len({f for f, _d in by_family_date}), "rows": rows}
