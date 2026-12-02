"""SPC detection engine — recomputation driver (change spc-engine, 3.7).

One code path serves backfill AND incremental updates: ``recompute_series``
rebuilds a series' segments, baselines, per-point state and signals from its
stored points. Per-series cost is O(n) with n ≤ ~2.7k (D8), so the 15-minute
poll recomputes every touched series and the nightly pass sweeps all of them
— "backfill equals incremental" by construction, verified by test.

Semantics per design D3:

1. **Segment**: event-known boundaries are hard constraints (phase 4 wires
   events; today existing event/manual segments' boundaries are honoured),
   PELT "rbf" runs on the range-passing values with tier min_size.
2. **Clean**: within-segment Hampel flags outliers (physical-range filtering
   already happened at ingestion; ``filtered`` points never enter statistics).
3. **Baseline**: provisional carry across boundaries (task 3.4), full Phase I
   at the tier floor (task 3.3); segments without a predecessor below the
   floor are insufficient and unmonitored.
4. **Monitor**: Phase II per point (task 3.5); EWMA/CUSUM reset at segment
   boundaries, carried within.
5. **Noise**: consecutive-segment σ_MR change >50 % marks the new segment's
   first signal ``noise_changed`` (task 3.6).
6. **Persist**: segments and signals are rebuilt per series (delete + bulk
   create under one transaction); points are bulk-updated. Filtered points
   are retained, never deleted.
"""

import logging

import numpy as np
from django.db import transaction

from qatrack.spc import models
from qatrack.spc import scope as scope_mod
from qatrack.spc.engine import monitor as monitor_mod
from qatrack.spc.engine import noise as noise_mod
from qatrack.spc.engine.cleaning import hampel_mask
from qatrack.spc.engine.provisional import baseline_after_boundary
from qatrack.spc.engine.segments import segment_points
from qatrack.spc.services.inference import local_date

logger = logging.getLogger("qatrack")

# outcomes that make a point more than "ok"
ACTION_RULES = frozenset({"beyond_limits", "cusum_breach"})


def _series_values(series, from_time=None):
    """Ordered (work_completed, id, value_clean) for the series' points."""
    qs = series.points.order_by("work_completed", "id")
    if from_time is not None:
        qs = qs.filter(work_completed__gte=from_time)
    return list(qs.values_list("id", "work_completed", "value_clean"))


def _event_boundaries(series, times):
    """Indices of event-known boundaries to honour as hard constraints.

    Two sources, both durable across segment rebuilds:

    * manual/event-sourced segments (pre-4.4 data and retroactive edits);
    * confirmed events (task 4.4) for the series' unit: events with a ticked
      affected-series M2M apply to those series only; events with an empty
      M2M (imported scanner events) apply machine-wide. ``data_error`` events
      are exclusions, not boundaries, and never appear here.
    """
    boundaries = set()
    manual = models.SpcSegment.objects.filter(
        series=series,
        source__in=(
            models.SpcSegment.SOURCE_EVENT,
            models.SpcSegment.SOURCE_MANUAL,
        ),
    ).values_list("valid_from", flat=True)
    starts = {t for _id, t, _v in times}
    for valid_from in manual:
        if valid_from in starts:
            boundaries.add(times.index(next(x for x in times if x[1] == valid_from)))

    first_date = local_date(times[0][1])
    last_date = local_date(times[-1][1])
    events = (
        models.SpcEvent.objects.filter(
            unit=series.unit,
            status=models.SpcEvent.STATUS_CONFIRMED,
            date__range=(first_date, last_date),
        )
        .exclude(type=models.SpcEvent.TYPE_DATA_ERROR)
        .order_by("date")
        .prefetch_related("affected_series")
    )
    point_times = [t for _id, t, _v in times]
    for event in events:
        affected_pks = {s.pk for s in event.affected_series.all()}
        if affected_pks and series.pk not in affected_pks:
            continue  # ticked to other series only
        idx = next(
            (i for i, t in enumerate(point_times) if local_date(t) >= event.date),
            None,
        )
        if idx is not None and idx > 0:
            boundaries.add(idx)
    return sorted(boundaries)


def _tier(series):
    return series.tier or models.SpcSeries.TIER_DAILY


def _segment_specs(
    values, tier, settle_count, event_boundaries, prev_centre=None, prev_sigma=None
):
    """Shared pipeline steps 2-5: per-segment Hampel, baselines, monitoring.

    Used by BOTH the full path (whole series) and the tail path (last stretch),
    which is what makes their outputs identical on the same inputs.
    Returns ``(segment_specs, noise_flagged)``.
    """
    finite_idx = np.flatnonzero(~np.isnan(values))
    boundaries = segment_points(
        values[finite_idx],
        tier=tier,
        event_boundaries=event_boundaries,
    )
    # map boundaries back to absolute indices in the full array
    abs_boundaries = [int(finite_idx[b]) for b in boundaries] or [0]

    segment_specs = []
    prev_c, prev_s = prev_centre, prev_sigma
    for si, start in enumerate(abs_boundaries):
        end = abs_boundaries[si + 1] if si + 1 < len(abs_boundaries) else len(values)
        seg_values = values[start:end]

        # Hampel within the segment over range-passing values
        finite_local = np.flatnonzero(~np.isnan(seg_values))
        hampel_local = np.ones(len(seg_values), dtype=bool)
        if finite_local.size:
            keep = hampel_mask(seg_values[finite_local])
            hampel_local[finite_local] = keep

        clean_for_baseline = np.where(hampel_local, seg_values, np.nan)
        state = baseline_after_boundary(
            clean_for_baseline,
            tier=tier,
            previous_centre=prev_c,
            previous_sigma=prev_s,
            settle=settle_count,
        )

        monitor_results = []
        if state["centre"] is not None and state["sigma_mr"] is not None:
            monitor_results = monitor_mod.monitor_segment(
                clean_for_baseline,
                centre=state["centre"],
                sigma=state["sigma_mr"],
            )

        segment_specs.append(
            {
                "start": start,
                "end": end,
                "hampel": hampel_local,
                "state": state,
                "monitor": monitor_results,
            }
        )
        if state["centre"] is not None and state["sigma_mr"] is not None:
            # predecessor for the next boundary: last clean centre value and
            # this segment's sigma (carry per design D3)
            prev_s = state["sigma_mr"]
            last_clean = [
                float(v)
                for v, ok in zip(clean_for_baseline, hampel_local)
                if ok and not np.isnan(v)
            ]
            if last_clean:
                prev_c = last_clean[-1]

    noise_flagged = {
        i
        for i, _ratio in noise_mod.noise_changes(
            [
                np.where(spec["hampel"], values[spec["start"] : spec["end"]], np.nan)
                for spec in segment_specs
            ],
            tier=tier,
        )
    }
    return segment_specs, noise_flagged


def _segment_matches(row, spec, point_rows):
    """Does the stored segment row equal what the spec would write?"""
    return (
        row.valid_from == point_rows[spec["start"]][1]
        and row.valid_to == point_rows[spec["end"] - 1][1]
        and row.centre == spec["state"]["centre"]
        and row.sigma_mr == spec["state"]["sigma_mr"]
        and row.n_points == spec["state"]["n_points"]
        and row.source
        == (
            models.SpcSegment.SOURCE_INITIAL
            if spec["first"]
            else models.SpcSegment.SOURCE_CHANGE_POINT
        )
        and row.status
        == (
            models.SpcSegment.STATUS_PROVISIONAL
            if spec["state"]["mode"] == "provisional"
            else models.SpcSegment.STATUS_CONFIRMED
        )
    )


def _persist_specs(series, specs, point_rows, noise_flagged, from_time=None):
    """Pipeline step 6: write segments/points/signals, diff-limited (D9/D4).

    Segments whose recomputed state equals the stored row are KEPT (same pk,
    zero writes) — settled history is immutable by construction. Points are
    bulk-updated only when a stored field actually changes; signals likewise
    (missing/changed rows created, stale rows deleted). ``from_time`` scopes
    the rebuild to the tail (delete only segments starting at/after it and
    signals on those points); None rebuilds the whole series.
    """
    segments_qs = series.segments.all()
    signals_qs = series.signals.all()
    if from_time is not None:
        segments_qs = segments_qs.filter(valid_from__gte=from_time)
        signals_qs = signals_qs.filter(work_completed__gte=from_time)

    existing_segments = {s.valid_from: s for s in segments_qs}
    keep, to_create = {}, []
    for spec in specs:
        valid_from = point_rows[spec["start"]][1]
        stored = existing_segments.get(valid_from)
        if stored is not None and _segment_matches(stored, spec, point_rows):
            keep[spec["start"]] = stored
        else:
            to_create.append(spec)
    kept_pks = {s.pk for s in keep.values()}
    segments_qs.exclude(pk__in=kept_pks).delete()

    segment_for_range = dict(keep)
    if to_create:
        new_rows = []
        for spec in to_create:
            state = spec["state"]
            new_rows.append(
                models.SpcSegment(
                    series=series,
                    valid_from=point_rows[spec["start"]][1],
                    valid_to=point_rows[spec["end"] - 1][1],
                    source=(
                        models.SpcSegment.SOURCE_INITIAL
                        if spec["first"]
                        else models.SpcSegment.SOURCE_CHANGE_POINT
                    ),
                    centre=state["centre"],
                    sigma_mr=state["sigma_mr"],
                    n_points=state["n_points"],
                    status=(
                        models.SpcSegment.STATUS_PROVISIONAL
                        if state["mode"] == "provisional"
                        else models.SpcSegment.STATUS_CONFIRMED
                    ),
                )
            )
        models.SpcSegment.objects.bulk_create(new_rows, batch_size=500)
        for spec, row in zip(to_create, new_rows):
            segment_for_range[spec["start"]] = row

    points_qs = models.SpcPoint.objects.filter(series=series)
    if from_time is not None:
        points_qs = points_qs.filter(work_completed__gte=from_time)
    points = {p.pk: p for p in points_qs}

    point_updates = []
    desired_signals = []
    for spec in specs:
        segment = segment_for_range[spec["start"]]
        state = spec["state"]
        for local_i, global_i in enumerate(range(spec["start"], spec["end"])):
            point = points[point_rows[global_i][0]]
            keep_flag = bool(spec["hampel"][local_i])
            monitor = spec["monitor"][local_i] if spec["monitor"] else None
            ewma = cusum_pos = cusum_neg = None
            provisional = False
            if monitor is not None:
                ewma = monitor["ewma"]
                cusum_pos = monitor["cusum_plus"]
                cusum_neg = monitor["cusum_minus"]
                provisional = state["mode"] in ("provisional", "reestimated")
            new_filtered = point.filtered
            new_reason = point.filter_reason
            if not keep_flag and not point.filtered:
                # Flag hampel outliers but RETAIN the value: statistics exclude
                # them via the flag (passed as NaN in-memory), and keeping the
                # stored value keeps recompute idempotent — pass 2 must see the
                # same input data as pass 1.
                new_filtered = True
                new_reason = "hampel outlier"

            # diff: only queue points whose stored state actually changes
            if (
                point.segment_id != segment.pk
                or point.ewma != ewma
                or point.cusum_pos != cusum_pos
                or point.cusum_neg != cusum_neg
                or point.provisional != provisional
                or point.filtered != new_filtered
                or point.filter_reason != new_reason
            ):
                point.segment = segment
                point.ewma = ewma
                point.cusum_pos = cusum_pos
                point.cusum_neg = cusum_neg
                point.provisional = provisional
                point.filtered = new_filtered
                point.filter_reason = new_reason
                point_updates.append(point)

            noise_here = (
                spec["index"] in noise_flagged
                and local_i == 0
                and state["centre"] is not None
            )
            if monitor is None and not noise_here:
                continue
            outcomes = {}
            status = models.SpcSignal.STATUS_OK
            if monitor is not None:
                for rule in ("beyond_limits", "ewma_breach", "cusum_breach"):
                    if monitor[rule]:
                        outcomes[rule] = True
                        if rule in ACTION_RULES:
                            status = models.SpcSignal.STATUS_ACTION
                        elif status == models.SpcSignal.STATUS_OK:
                            status = models.SpcSignal.STATUS_WARN
                if monitor["nelson"]:
                    outcomes["nelson"] = monitor["nelson"]
                    if status == models.SpcSignal.STATUS_OK:
                        status = models.SpcSignal.STATUS_WARN
            if noise_here:
                outcomes["noise_changed"] = True
            if not outcomes:
                continue
            desired_signals.append((point, outcomes, status, noise_here))

    # diff signals: keep identical rows, create missing/changed
    stored_signals = {s.work_completed: s for s in signals_qs}
    to_create_signals = []
    for point, outcomes, status, noise_here in desired_signals:
        stored = stored_signals.get(point.work_completed)
        if (
            stored is not None
            and stored.rule_outcomes == outcomes
            and stored.status == status
            and stored.noise_changed == noise_here
        ):
            continue  # identical: zero writes
        if stored is not None:
            stored.delete()
        to_create_signals.append(
            models.SpcSignal(
                series=series,
                point=point,
                work_completed=point.work_completed,
                rule_outcomes=outcomes,
                status=status,
                noise_changed=noise_here,
            )
        )
    # drop scoped signals whose point no longer signals at all
    desired_times = {point.work_completed for point, _o, _s, _n in desired_signals}
    for wc, stored in stored_signals.items():
        if wc not in desired_times:
            stored.delete()

    if point_updates:
        models.SpcPoint.objects.bulk_update(
            point_updates,
            fields=[
                "segment",
                "ewma",
                "cusum_pos",
                "cusum_neg",
                "provisional",
                "filtered",
                "filter_reason",
                "value_clean",
            ],
            batch_size=2000,
        )
    if to_create_signals:
        models.SpcSignal.objects.bulk_create(to_create_signals, batch_size=2000)

    return {
        "segments": len(segment_for_range),
        "points": len(point_updates),
        "signals": len(to_create_signals),
        # count only noise flags actually written (diff-limited, 3.14)
        "noise": sum(1 for s in to_create_signals if s.noise_changed),
    }


@transaction.atomic
def recompute_series(series):
    """Rebuild segments/baselines/state/signals for one series. Idempotent."""
    tier = _tier(series)
    rows = _series_values(series)
    if not rows:
        series.segments.all().delete()
        series.signals.all().delete()
        return {"segments": 0, "points": 0, "signals": 0, "noise": 0}

    values = np.array([r[2] if r[2] is not None else np.nan for r in rows])

    # settle-then-freeze window (design D10): config override, module default
    scope_defaults, _areas = scope_mod.load_scope()
    settle_count = scope_mod.settle_count_for_tier(tier, scope_defaults)

    specs, noise_flagged = _segment_specs(
        values,
        tier,
        settle_count,
        _event_boundaries(series, rows),
    )
    for i, spec in enumerate(specs):
        spec["index"] = i
        spec["first"] = i == 0
        spec["times"] = rows[spec["start"] : spec["end"]]
    return _persist_specs(series, specs, rows, noise_flagged)


@transaction.atomic
def recompute_series_tail(series):
    """Append-path evaluation: rebuild only the open segment's stretch (D9).

    Loads points from the open segment's ``valid_from`` onwards, re-runs PELT
    on that slice alone, splits it when an interior boundary appears, and
    writes only slice rows (settled segments are never rewritten). Falls back
    to the full path when there is no open segment or an event boundary
    exists inside the slice.
    """
    open_segment = series.segments.order_by("-valid_from").first()
    if open_segment is None:
        return recompute_series(series)

    rows = _series_values(series, from_time=open_segment.valid_from)
    if not rows:
        return {"segments": 0, "points": 0, "signals": 0, "noise": 0}

    tier = _tier(series)
    scope_defaults, _areas = scope_mod.load_scope()
    settle_count = scope_mod.settle_count_for_tier(tier, scope_defaults)

    event_bounds = _event_boundaries(series, rows)
    if any(b > 0 for b in event_bounds):
        # an event boundary lands inside the slice — exactness requires the
        # full path (design D1 trigger list)
        return recompute_series(series)

    # predecessor state for the slice's first segment: the stored sigma plus
    # the last clean VALUE of the previous segment (what the full path carries
    # in memory across its loop)
    predecessor = (
        series.segments.filter(valid_from__lt=open_segment.valid_from)
        .order_by("-valid_from")
        .first()
    )
    prev_centre = prev_sigma = None
    if predecessor is not None:
        prev_sigma = predecessor.sigma_mr
        prev_point = (
            predecessor.points.filter(filtered=False)
            .order_by("-work_completed", "-id")
            .values_list("value_clean", flat=True)
            .first()
        )
        prev_centre = prev_point

    values = np.array([r[2] if r[2] is not None else np.nan for r in rows])
    specs, noise_flagged = _segment_specs(
        values,
        tier,
        settle_count,
        [b for b in event_bounds if b == 0],
        prev_centre=prev_centre,
        prev_sigma=prev_sigma,
    )
    for i, spec in enumerate(specs):
        spec["index"] = i
        spec["first"] = predecessor is None and i == 0
        spec["times"] = rows[spec["start"] : spec["end"]]
    return _persist_specs(
        series, specs, rows, noise_flagged, from_time=open_segment.valid_from
    )
