"""Tolerance catalogue service (change spc-clinical-boards, tasks 1.8/1.10).

One row per tracked clinical (unit, test): the tolerance band in force (via
the UnitTestInfo), its type, its source and the integrity flags the MPPG 8.b
review cares about — zero-width band, missing band, one-sided band, band
differing from peer units running the same test within a dashboard class,
and absolute/percent type mismatch across peers (design D6).

Peer groups are (test, dashboard class): a band shape is compared against
the modal shape of its group, so outlier units are flagged, not the majority.
"""

import statistics
from collections import Counter

from django.db.models import OuterRef, Subquery

from qatrack.qa import models as qa_models
from qatrack.qa.utils import get_internal_user
from qatrack.spc import models as spc_models
from qatrack.spc.scope import (
    areas_for_lane,
    dashboard_class_for,
    hidden_units_q,
)
from qatrack.spc.services.coverage import area_map


def clinical_areas():
    """Scope area names of the clinical lane (everything the lanes mapping
    does not send to the MPC board)."""
    return areas_for_lane("clinical")


def _diff_out_of_band(tol, ref, centre):
    """True when the centre, as an offset from the reference (percent
    bands converted at the reference — QATrack+ tolerances compare
    ``diff = value - reference`` against the band, spc-triage-
    recalibration census v2), lies beyond the action band."""
    if tol is None or ref is None or centre is None:
        return False
    if tol.act_low is None or tol.act_high is None:
        return False
    if tol.type == "percent":
        if ref == 0:
            return False
        diff = (centre - ref) / abs(ref) * 100.0
    else:
        diff = centre - ref
    return diff < float(tol.act_low) or diff > float(tol.act_high)


def _recent_verdicts_pass(series, n=3):
    """True when the series' last n stored instance verdicts are all ok —
    myQA verdicts agreeing while the centre sits outside the band
    identifies a stale or convention-mismatched reference, not a
    violation."""
    vals = list(
        spc_models.SpcPoint.objects.filter(series=series, test_instance__isnull=False)
        .order_by("-work_completed", "-id")
        .values_list("test_instance__pass_fail", flat=True)[:n]
    )
    return bool(vals) and all(v == qa_models.OK for v in vals)


def offset_band_candidates(areas=None):
    """Catalogue rows flagged ``centre_out_of_band`` with their series —
    the fix_spc_bands candidates (spc-triage-recalibration task 1.2).

    Returns [(row, series, centre, proposal)]. ``proposal`` carries the
    suggested correction for review: for absolute bands, the reference
    re-centred on the stable reading with the band kept (the stale/
    convention-mismatched reference class); for percent bands, review-only
    (the census found these are decommissioned-unit data, not reference
    corrections).
    """
    if areas is None:
        areas = clinical_areas()
    slug_areas = area_map()
    latest_seg = spc_models.SpcSegment.objects.filter(series=OuterRef("pk")).order_by(
        "-valid_from"
    )
    candidates = []
    for series in (
        spc_models.SpcSeries.objects.filter(
            hidden_units_q(),
            enabled=True,
            derived_kind=spc_models.SpcSeries.KIND_RAW,
            test__isnull=False,
        )
        .select_related("unit", "test")
        .annotate(
            seg_centre=Subquery(latest_seg.values("centre")[:1]),
        )
    ):
        area = slug_areas.get(series.slug, "unassigned")
        if area not in areas:
            continue
        uti = (
            qa_models.UnitTestInfo.objects.filter(unit=series.unit, test=series.test)
            .select_related("tolerance", "reference")
            .first()
        )
        if uti is None or uti.tolerance is None or uti.reference is None:
            continue
        centre = series.seg_centre
        tol = uti.tolerance
        ref = uti.reference.value
        if centre is None or not _diff_out_of_band(tol, ref, centre):
            continue
        if not _recent_verdicts_pass(series):
            continue
        row = {
            "unit_name": series.unit.name,
            "test_name": series.test.name,
            "area": area,
            "centre": _round(centre),
            "reference": _round(ref),
            "tol_type": tol.type,
            "band": (tol.act_low, tol.tol_low, tol.tol_high, tol.act_high),
        }
        if float(tol.act_high) == float(tol.act_low):
            proposal = {
                "kind": "review-only",
                "note": (
                    "zero-width action band — no reference value can satisfy "
                    "it; set a real tolerance before anything else"
                ),
            }
        elif tol.type == "percent":
            proposal = _percent_band_proposal(tol, series, centre, ref, row)
        else:
            # keep the band's width/shape, re-centre it on the stable reading
            half_width = (float(tol.act_high) - float(tol.act_low)) / 2.0
            proposal = {
                "kind": "reference",
                "current_reference": _round(ref),
                "suggested_reference": _round(centre - half_width - float(tol.act_low)),
                "band": row["band"],
                "note": "absolute band kept; reference moved to the stable centre",
            }
        candidates.append((row, series, centre, proposal))
    return candidates


def _recent_clean_values(series, n=12):
    """The most recent clean point values for a series (newest first)."""
    return list(
        spc_models.SpcPoint.objects.filter(
            series=series, filtered=False, value_clean__isnull=False
        )
        .order_by("-work_completed")
        .values_list("value_clean", flat=True)[:n]
    )


def _percent_band_proposal(tol, series, centre, ref, row):
    """Proposal for a percent band whose centre sits beyond it.

    A reference move is only sound when the recent readings scatter well
    inside the action band (2026-12-11 physics review): a stable series
    gets re-centred (e.g. a new machine whose commissioning reference
    never tracked its output), while a series whose LIVE data scatters
    wider than the band has a measurement-process problem that no
    reference value fixes — it stays review-only.
    """
    vals = _recent_clean_values(series)
    half_band = (float(tol.act_high) - float(tol.act_low)) / 2.0 / 100.0
    if len(vals) >= 5:
        mean = statistics.fmean(vals)
        scatter = statistics.pstdev(vals) / abs(mean) if mean else None
        if scatter is not None and scatter <= half_band:
            return {
                "kind": "reference",
                "current_reference": _round(ref),
                "suggested_reference": _round(
                    centre / (1.0 + (float(tol.act_high) + float(tol.act_low)) / 200.0)
                ),
                "band": row["band"],
                "note": (
                    f"percent band kept; reference moved to the stable centre "
                    f"(recent scatter {scatter:.1%} fits inside the band)"
                ),
            }
        detail = (
            f"recent scatter {scatter:.0%} is wider than the band"
            if scatter is not None
            else "recent readings are not usable"
        )
        return {
            "kind": "review-only",
            "note": (
                f"percent band with the centre beyond it and {detail} — the "
                f"live measurement process scatters beyond tolerance; needs "
                f"physicist review, not a reference move"
            ),
        }
    return {
        "kind": "review-only",
        "note": (
            "percent band with the centre beyond it but fewer than 5 recent "
            "points — too thin to re-centre safely; review once the series "
            "builds history"
        ),
    }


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
    latest_seg = spc_models.SpcSegment.objects.filter(series=OuterRef("pk")).order_by(
        "-valid_from"
    )
    series_qs = (
        spc_models.SpcSeries.objects.filter(
            hidden_units_q(),
            enabled=True,
            derived_kind=spc_models.SpcSeries.KIND_RAW,
            test__isnull=False,
        )
        .select_related("unit", "unit__type", "test")
        .annotate(
            seg_centre=Subquery(latest_seg.values("centre")[:1]),
        )
    )
    for series in series_qs:
        area = slug_areas.get(series.slug, "unassigned")
        if area not in areas:
            continue
        key = (series.unit_id, series.test_id)
        if key in seen:
            continue
        seen.add(key)
        tracked.append((series.unit, series.test, area, series))

    utis = {}
    if tracked:
        for uti in qa_models.UnitTestInfo.objects.filter(
            unit_id__in={u.pk for u, _t, _a, _s in tracked},
            test_id__in={t.pk for _u, t, _a, _s in tracked},
        ).select_related("tolerance", "reference", "tolerance__created_by"):
            utis[(uti.unit_id, uti.test_id)] = uti

    rows = []
    for unit, test, area, series in tracked:
        uti = utis.get((unit.pk, test.pk))
        tol = uti.tolerance if uti is not None else None
        flags = {"missing": tol is None}
        flags.update(_band_flags(tol))
        flags["centre_out_of_band"] = (
            tol is not None
            and uti is not None
            and uti.reference is not None
            and _diff_out_of_band(tol, uti.reference.value, series.seg_centre)
            and _recent_verdicts_pass(series)
        )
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
                "centre": _round(series.seg_centre),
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
