"""Data-coverage report (change spc-clinical-boards, design D12).

Read-only census of tracked readings that have no analysis point: for every
enabled raw series, the qualifying TestInstances (valued, not skipped, in a
session) are anti-joined against ``SpcPoint`` and counted — regardless of
the series watermark, which is exactly the gap the watermark poll cannot
see. Counting is direct per-series (~30 s across the registry) so the
numbers are exact; the nightly's aggregate set-diff
(``nightly._missing_point_pairs``) is only the cheap trigger that decides
which series the catch-up visits.

Shared by the ``spc_coverage`` command (task 0.3) and the weekly
assessment's coverage summary (task 2.9).
"""

from qatrack.qa import models as qa_models
from qatrack.spc import models
from qatrack.spc.scope import load_scope, resolve_series_spec
from qatrack.spc.services.ingest import series_slug


def area_map():
    """``{series_slug: area_name}`` via the same replay the registry sync uses.

    First (lowest-pk) UTC wins per slug, mirroring ``spc_sync_series`` so the
    report's area attribution matches the registry exactly.
    """
    mapping = {}
    seen = set()
    utcs = qa_models.UnitTestCollection.objects.select_related("unit", "frequency")
    for utc in utcs.iterator():
        tests_object = utc.tests_object  # generic FK: TestList or TestListCycle
        if tests_object is None or not isinstance(tests_object, qa_models.TestList):
            continue  # cycles are out of scope for the registry
        memberships = qa_models.TestListMembership.objects.filter(
            test_list=tests_object
        ).select_related("test")
        for membership in memberships.iterator():
            spec = resolve_series_spec(utc.unit, utc, membership.test)
            if spec is None:
                continue
            slug = series_slug(utc.unit, membership.test)
            if slug in seen:
                continue
            seen.add(slug)
            mapping[slug] = spec.area.name
    return mapping


def missing_point_count(series):
    """Qualifying instances of the series' (unit, test) with no point yet."""
    return (
        qa_models.TestInstance.objects.filter(
            unit_test_info__unit=series.unit,
            unit_test_info__test=series.test,
            value__isnull=False,
            skipped=False,
        )
        .exclude(test_list_instance__isnull=True)
        .filter(spc_points__isnull=True)
        .count()
    )


def coverage_by_area(wanted_areas=None, detail=False):
    """Per-area coverage census.

    Returns ``(rows, total_missing, total_series)`` where ``rows`` is a list
    of ``{"area", "series", "gapped", "missing"}`` dicts (one per scope area
    in scope.yaml order, plus an ``unassigned`` catch-all for registry rows
    the replay could not attribute). ``gapped`` counts series holding at
    least one unanalysed reading; with ``detail`` each row also carries
    ``"series_detail"`` — ``[(slug, missing), ...]`` for its gapped series.
    """
    areas = [a.name for a in load_scope()[1]]
    rows = {
        name: {
            "area": name,
            "series": 0,
            "gapped": 0,
            "missing": 0,
            "series_detail": [],
        }
        for name in areas
    }
    rows["unassigned"] = {
        "area": "unassigned",
        "series": 0,
        "gapped": 0,
        "missing": 0,
        "series_detail": [],
    }
    slug_areas = area_map()
    series_qs = (
        models.SpcSeries.objects.filter(
            enabled=True, derived_kind=models.SpcSeries.KIND_RAW
        )
        .select_related("unit", "test")
        .order_by("pk")
    )
    total_missing = total_series = 0
    for series in series_qs.iterator():
        total_series += 1
        area = slug_areas.get(series.slug, "unassigned")
        if wanted_areas and area not in wanted_areas:
            continue
        missing = missing_point_count(series)
        if not missing:
            continue
        row = rows[area]
        row["series"] += 1
        row["gapped"] += 1
        row["missing"] += missing
        total_missing += missing
        if detail:
            row["series_detail"].append((series.slug, missing))
    ordered = [rows[name] for name in areas] + [rows["unassigned"]]
    return ordered, total_missing, total_series
