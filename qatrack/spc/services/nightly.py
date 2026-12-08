"""Nightly SPC operations: incremental pass + verification slice (3.15/3.16).

The nightly contract (design D5/D10):

1. **Incremental pass** — series with new points since their watermark,
   most recently touched first. ``ingest_series`` appends and evaluates via
   the append path (tail recompute), so per-series cost ∝ new data.
2. **Verification slice** — fully re-segment the series whose
   ``last_full_check`` is oldest (never-verified first), up to
   ``SPC_VERIFY_FRACTION`` of the registry or the time budget, whichever
   comes first. A full result that disagrees with the stored incremental
   state (a boundary moved/vanished by more than the PELT ``jump``
   tolerance) is logged as **segment drift**, the full result is stored, and
   a candidate event documents it for the review surface.
3. **Budget** — both passes stop cleanly at ``SPC_NIGHTLY_BUDGET_MINUTES``
   (default 45); progress persists per series, so the next run resumes
   without duplicating work. Everything runs detached from the task queue.

Task 5.5's ``spc_nightly`` extends :func:`run_nightly` with the forecast
refresh; the schedule registration itself lives in task 7.4.
"""

import logging
import math
import time

from django.conf import settings
from django.db.models import Count, Max
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.spc import models
from qatrack.spc.engine.segments import jump_for_length
from qatrack.spc.services.inference import local_date
from qatrack.spc.services.ingest import ingest_series
from qatrack.spc.services.recompute import recompute_series

logger = logging.getLogger("qatrack")

DEFAULT_BUDGET_MINUTES = 45
DEFAULT_VERIFY_FRACTION = 1 / 14

#: candidate bookkeeping for drift reports
DRIFT_CHECK_TYPE = "verification drift"


def budget_minutes():
    return float(
        getattr(settings, "SPC_NIGHTLY_BUDGET_MINUTES", DEFAULT_BUDGET_MINUTES)
    )


def verify_fraction():
    return float(getattr(settings, "SPC_VERIFY_FRACTION", DEFAULT_VERIFY_FRACTION))


def _interior_boundary_indices(series):
    """Indices (in point order) of stored boundaries, excluding the first."""
    times = [
        t
        for t in series.points.order_by("work_completed", "id").values_list(
            "work_completed", flat=True
        )
    ]
    bounds = list(
        series.segments.order_by("valid_from").values_list("valid_from", flat=True)
    )
    interior = bounds[1:]  # the first segment always starts at point 0
    indices = []
    for b in interior:
        idx = next((i for i, t in enumerate(times) if t >= b), None)
        if idx is not None:
            indices.append(idx)
    return indices


def _drift_report(series, before, after, tolerance):
    """Human-readable drift detail, or None when boundaries agree.

    A boundary counts as preserved when a boundary exists within ±
    ``tolerance`` points of it (the PELT ``jump`` approximation, design D9 —
    C1: differences within the jump are the approximation working as
    designed, not drift).
    """
    unmatched_after = [
        i for i in after if not any(abs(i - b) <= tolerance for b in before)
    ]
    unmatched_before = [
        i for i in before if not any(abs(i - b) <= tolerance for b in after)
    ]
    if not unmatched_after and not unmatched_before:
        return None
    parts = []
    if unmatched_before:
        parts.append(f"boundaries vanished/moved: point indices {unmatched_before}")
    if unmatched_after:
        parts.append(f"new boundaries: point indices {unmatched_after}")
    return "; ".join(parts)


def verify_series(series):
    """Fully re-segment one series and report segment drift (or None)."""
    n_points = series.points.count()
    tolerance = max(jump_for_length(n_points), 1)

    before = _interior_boundary_indices(series)
    recompute_series(series)
    after = _interior_boundary_indices(series)

    detail = _drift_report(series, before, after, tolerance)
    if detail is not None:
        logger.warning(
            "Segment drift on %s: %s (full result stored)", series.slug, detail
        )
        today = local_date(timezone.now())
        event, _created = models.SpcEvent.objects.get_or_create(
            unit=series.unit,
            date=today,
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            check_type=DRIFT_CHECK_TYPE,
            defaults={
                "status": models.SpcEvent.STATUS_CANDIDATE,
                "note": f"Verification slice found segment drift: {detail}.",
            },
        )
        event.affected_series.add(series)
        if series.slug not in event.note:
            event.note = f"{event.note} [{series.slug}: {detail}]"
            event.save()

    series.last_full_check = timezone.now()
    series.save(update_fields=["last_full_check", "modified"])
    return detail


def verify_slice(
    fraction=None,
    budget_until=None,
    stdout=None,
):
    """Re-verify the oldest-checked slice of the registry.

    Processes at most ``fraction`` of the enabled series (default 1/14, so a
    full cycle completes in 14 nights), oldest ``last_full_check`` first
    (never-verified first), stopping at ``budget_until`` (a monotonic
    deadline). Returns ``{"verified": n, "drifted": n, "elapsed": s}``.
    """
    fraction = fraction if fraction is not None else verify_fraction()
    total = models.SpcSeries.objects.filter(enabled=True).count()
    target = max(1, math.ceil(total * fraction)) if fraction > 0 else total

    started = time.monotonic()
    verified = drifted = 0
    pending = (
        models.SpcSeries.objects.filter(enabled=True)
        .order_by("last_full_check")
        .iterator()
    )
    for series in pending:
        if verified >= target:
            break
        if budget_until is not None and time.monotonic() >= budget_until:
            break
        detail = verify_series(series)
        verified += 1
        if detail is not None:
            drifted += 1
        if stdout is not None and verified % 25 == 0:
            stdout.write(
                f"  verified {verified}/{target} ({drifted} drifted), "
                f"{time.monotonic() - started:.0f}s"
            )
    return {
        "verified": verified,
        "drifted": drifted,
        "elapsed": time.monotonic() - started,
    }


def _newest_instance_by_series():
    """{(unit_id, test_id): newest TestInstance work_completed} — one
    aggregate over TestInstance (~1.5M rows, <1 s). The per-row correlated
    EXISTS version of this filter took >30 min on production, which is why
    this map exists.
    """
    rows = (
        qa_models.TestInstance.objects.filter(
            value__isnull=False,
            skipped=False,
            unit_test_info__isnull=False,
        )
        .values("unit_test_info__unit_id", "unit_test_info__test_id")
        .annotate(latest=Max("work_completed"))
    )
    return {
        (r["unit_test_info__unit_id"], r["unit_test_info__test_id"]): r["latest"]
        for r in rows
    }


def _missing_point_pairs():
    """``{(unit_id, test_id)}`` whose qualifying instances outnumber held points.

    Backdated arrivals never raise a series' newest-instance date, so the
    watermark prefilter cannot see them (design D12). Detection is a
    registry-wide COUNT on each side — instance history vs held points —
    never a per-series correlated anti-join (the >30 min production lesson
    behind ``_newest_instance_by_series``). A pair in this set has at least
    one qualifying instance with no analysis point: the catch-up path in
    ``ingest_series`` owns the precise selection.
    """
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
        models.SpcPoint.objects.filter(series__enabled=True, series__test__isnull=False)
        .values("series__unit_id", "series__test_id")
        .annotate(n=Count("id"))
    ):
        point_counts[(r["series__unit_id"], r["series__test_id"])] = r["n"]
    return {
        key
        for key, n in instance_counts.items()
        if key in point_counts and n > point_counts[key]
    }


def incremental_pass(budget_until=None, stdout=None):
    """Watermark-polling ingest, newest-touched first.

    One aggregate query finds the newest TestInstance per (unit, test); a
    series is visited only when that is NEWER than its watermark (or the
    series was never ingested), so quiet series never enter Python — a
    quiet tick sweeps the whole registry in seconds. Never-stamped series
    that already hold points (backfilled, then their instances were
    skipped/emptied — invisible to the instance map) are also visited once
    for the stamp-from-points path. A second aggregate pair detects series
    whose instance history has outgrown their held points (backdated
    catch-up due, design D12) — those are visited too, and each visited
    ``ingest_series`` appends new points and evaluates via the append path
    (or the full path when the insertion sat inside held history).
    """
    started = time.monotonic()
    touched = points = filtered = resegmented = 0
    latest_by_series = _newest_instance_by_series()
    missing_pairs = _missing_point_pairs()
    stampable = set(
        models.SpcPoint.objects.filter(
            series__enabled=True, series__last_watermark__isnull=True
        )
        .values_list("series_id", flat=True)
        .distinct()
    )
    qs = models.SpcSeries.objects.filter(enabled=True, test__isnull=False).order_by(
        "-last_watermark"
    )
    due = []
    for series in qs:
        latest = latest_by_series.get((series.unit_id, series.test_id))
        if latest is not None and (
            series.last_watermark is None or latest > series.last_watermark
        ):
            due.append(series)
        elif series.last_watermark is None and series.pk in stampable:
            due.append(series)
        elif (series.unit_id, series.test_id) in missing_pairs:
            due.append(series)
    for series in due:
        if budget_until is not None and time.monotonic() >= budget_until:
            break
        try:
            stats = ingest_series(series)
        except Exception as exc:  # noqa: BLE001 — one bad series must not stop the pass
            logger.exception("Ingest failed for %s: %s", series.slug, exc)
            continue
        touched += 1
        points += stats["points"]
        filtered += stats["filtered"]
        resegmented += stats.get("resegmented", 0)
        if stdout is not None and touched % 500 == 0:
            stdout.write(
                f"  ingested {touched} series (+{points} points, "
                f"{filtered} filtered), {time.monotonic() - started:.0f}s"
            )
    return {
        "series": touched,
        "points": points,
        "filtered": filtered,
        "resegmented": resegmented,
        "elapsed": time.monotonic() - started,
    }


def run_nightly(
    budget_minutes_value=None,
    verify_fraction_value=None,
    skip_ingest=False,
    skip_verify=False,
    stdout=None,
):
    """The nightly contract: incremental pass, then verification slice.

    Stops cleanly at the budget; per-series progress persists, so the next
    run resumes. Returns a summary dict (also logged).
    """
    budget = (
        budget_minutes_value if budget_minutes_value is not None else budget_minutes()
    )
    deadline = time.monotonic() + budget * 60 if budget > 0 else None

    summary = {"budget_minutes": budget}
    if not skip_ingest:
        summary["ingest"] = incremental_pass(budget_until=deadline, stdout=stdout)
        if stdout is not None:
            reseg = summary["ingest"].get("resegmented", 0)
            stdout.write(
                f"incremental pass: {summary['ingest']['series']} series, "
                f"+{summary['ingest']['points']} points"
                + (f", {reseg} re-segmented" if reseg else "")
                + f", {summary['ingest']['elapsed']:.0f}s"
            )
    if not skip_verify:
        summary["verification"] = verify_slice(
            fraction=verify_fraction_value,
            budget_until=deadline,
            stdout=stdout,
        )
        if stdout is not None:
            stdout.write(
                f"verification slice: {summary['verification']['verified']} "
                f"verified, {summary['verification']['drifted']} drifted, "
                f"{summary['verification']['elapsed']:.0f}s"
            )
    summary["finished_at"] = timezone.now()
    logger.info("SPC nightly run: %s", summary)
    return summary
