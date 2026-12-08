"""Tolerance catalogue service (change spc-clinical-boards, tasks 1.8/1.10).

One row per tracked clinical (unit, test): the tolerance band in force (via
the UnitTestInfo), its type, its source and the integrity flags the MPPG 8.b
review cares about — zero-width band, missing band, one-sided band, band
differing from peer units running the same test within a dashboard class,
and absolute/percent type mismatch across peers (design D6).

Peer groups are (test, dashboard class): a band shape is compared against
the modal shape of its group, so outlier units are flagged, not the majority.
"""

from collections import Counter

from qatrack.qa import models as qa_models
from qatrack.qa.utils import get_internal_user
from qatrack.spc import models as spc_models
from qatrack.spc.scope import dashboard_class_for, load_scope
from qatrack.spc.services.coverage import area_map

MPC_AREAS = frozenset({"mpc", "mpc_leaf"})


def clinical_areas():
    """Scope area names of the clinical lane (everything but the MPC areas)."""
    return [a.name for a in load_scope()[1] if a.name not in MPC_AREAS]


def _round(value):
    return round(float(value), 6) if value is not None else None


def _band_shape(tol):
    """Comparable identity of a band (type + all four offsets)."""
    if tol is None:
        return None
    return (
        tol.type,
        _round(tol.act_low),
        _round(tol.tol_low),
        _round(tol.tol_high),
        _round(tol.act_high),
    )


def _band_flags(tol):
    flags = {"zero_width": False, "one_sided": False}
    if tol is None:
        return flags
    tol_low, tol_high = tol.tol_low, tol.tol_high
    present = [
        v for v in (tol.act_low, tol_low, tol_high, tol.act_high) if v is not None
    ]
    if present:
        # exactly one side open while the other carries limits
        flags["one_sided"] = (tol_low is None) != (tol_high is None)
        flags["zero_width"] = all(abs(float(v)) < 1e-12 for v in present)
    return flags


def catalog_rows(areas=None):
    """Catalogue rows for tracked (unit, test) pairs.

    ``areas`` restricts the scope (default: the clinical lane). Returns a
    list of dicts with unit/test identity, the band, its source, the flags
    and the peer-group size.
    """
    if areas is None:
        areas = clinical_areas()
    slug_areas = area_map()
    internal_user = get_internal_user()

    tracked = []
    seen = set()
    series_qs = spc_models.SpcSeries.objects.filter(
        enabled=True, derived_kind=spc_models.SpcSeries.KIND_RAW, test__isnull=False
    ).select_related("unit", "unit__type", "test")
    for series in series_qs:
        area = slug_areas.get(series.slug, "unassigned")
        if area not in areas:
            continue
        key = (series.unit_id, series.test_id)
        if key in seen:
            continue
        seen.add(key)
        tracked.append((series.unit, series.test, area))

    utis = {}
    if tracked:
        for uti in qa_models.UnitTestInfo.objects.filter(
            unit_id__in={u.pk for u, _t, _a in tracked},
            test_id__in={t.pk for _u, t, _a in tracked},
        ).select_related("tolerance", "reference", "tolerance__created_by"):
            utis[(uti.unit_id, uti.test_id)] = uti

    rows = []
    for unit, test, area in tracked:
        uti = utis.get((unit.pk, test.pk))
        tol = uti.tolerance if uti is not None else None
        flags = {"missing": tol is None}
        flags.update(_band_flags(tol))
        if tol is not None:
            source = "myQA" if tol.created_by_id == internal_user.pk else "manual"
        else:
            source = "none"
        rows.append(
            {
                "unit_number": unit.number,
                "unit_name": unit.name,
                "unit_class": dashboard_class_for(unit.type.name) or "other",
                "test_slug": test.slug,
                "test_name": test.name,
                "area": area,
                "uti_active": bool(uti.active) if uti is not None else False,
                "tol_type": tol.type if tol is not None else None,
                "tol_low": _round(tol.tol_low) if tol is not None else None,
                "act_low": _round(tol.act_low) if tol is not None else None,
                "tol_high": _round(tol.tol_high) if tol is not None else None,
                "act_high": _round(tol.act_high) if tol is not None else None,
                "reference": (
                    _round(uti.reference.value)
                    if uti is not None and uti.reference is not None
                    else None
                ),
                "source": source,
                "flags": flags,
                "peer_mismatch": False,
                "type_mismatch": False,
                "peers": 0,
            }
        )

    # peer groups: (test, dashboard class) — flag outliers against the modal
    # band shape and flag absolute/percent type mismatches
    groups = {}
    for row in rows:
        groups.setdefault((row["test_slug"], row["unit_class"]), []).append(row)
    for members in groups.values():
        n = len(members)
        for row in members:
            row["peers"] = n
        if n <= 1:
            continue
        shapes = Counter(_band_shape_by_values(m) for m in members)
        modal = shapes.most_common(1)[0][0]
        types = Counter(m["tol_type"] for m in members)
        modal_type = types.most_common(1)[0][0]
        for row in members:
            shape = _band_shape_by_values(row)
            row["peer_mismatch"] = shape != modal
            row["type_mismatch"] = row["tol_type"] != modal_type
    rows.sort(key=lambda r: (r["area"], r["test_name"], r["unit_name"]))
    return rows


def _band_shape_by_values(row):
    return (
        row["tol_type"],
        row["act_low"],
        row["tol_low"],
        row["tol_high"],
        row["act_high"],
    )
