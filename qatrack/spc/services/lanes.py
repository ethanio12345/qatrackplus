"""Lane series lookup (change spc-clinical-boards, design D1).

Which series belong to a presentation lane, derived from the
``dashboard.lanes`` mapping and the registry-sync area attribution. The pk
sets are cached (shared DatabaseCache) with the enabled-series count bound
into the entry so a registry sync mid-TTL recomputes instead of leaving new
series invisible. A cold build replays the scope resolution (~20 s).
"""

from django.core.cache import cache

from qatrack.spc import models
from qatrack.spc.scope import areas_for_lane
from qatrack.spc.services.coverage import area_map

LANE_CACHE_KEY = "spc_lane_series_pks"
LANE_CACHE_TTL = 60 * 60 * 12


def lane_series_pks(lane, refresh=False):
    """pks of enabled series whose scope area maps to ``lane``.

    A slug the scope replay cannot attribute (registry pre-dating a scope
    edit) counts as clinical — the same default ``lane_for_area`` uses for
    unknown areas — and therefore belongs to NO other lane: every lane but
    clinical requires an explicit area match, keeping the pk sets a
    partition.
    """
    key = f"{LANE_CACHE_KEY}:{lane}"
    total = models.SpcSeries.objects.filter(enabled=True).count()
    cached = None if refresh else cache.get(key)
    if cached is not None and cached[0] == total:
        return cached[1]
    areas = set(areas_for_lane(lane))
    slug_areas = area_map()
    if lane == "clinical":
        pks = tuple(
            pk
            for pk, slug in models.SpcSeries.objects.filter(enabled=True).values_list(
                "pk", "slug"
            )
            if slug not in slug_areas or slug_areas.get(slug) in areas
        )
    else:
        pks = tuple(
            pk
            for pk, slug in models.SpcSeries.objects.filter(enabled=True).values_list(
                "pk", "slug"
            )
            if slug_areas.get(slug) in areas
        )
    cache.set(key, (total, pks), LANE_CACHE_TTL)
    return pks
