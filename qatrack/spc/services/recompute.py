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


def _series_values(series):
    """Ordered (work_completed, id, value_clean) for the series' points."""
    return list(
        series.points.order_by("work_completed", "id").values_list(
            "id", "work_completed", "value_clean"
        )
    )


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


@transaction.atomic
def recompute_series(series):
    """Rebuild segments/baselines/state/signals for one series. Idempotent."""
    tier = _tier(series)
    rows = _series_values(series)
    if not rows:
        series.segments.all().delete()
        series.signals.all().delete()
        return {"segments": 0, "points": 0, "signals": 0, "noise": 0}

    point_ids = [r[0] for r in rows]
    times = rows  # (id, work_completed, value_clean)
    values = np.array([r[2] if r[2] is not None else np.nan for r in rows])

    # settle-then-freeze window (design D10): config override, module default
    scope_defaults, _areas = scope_mod.load_scope()
    settle_count = scope_mod.settle_count_for_tier(tier, scope_defaults)

    # 1. segment on range-passing values (filtered points are already NaN)
    finite_idx = np.flatnonzero(~np.isnan(values))
    boundaries = segment_points(
        values[finite_idx],
        tier=tier,
        event_boundaries=_event_boundaries(series, times),
    )
    # map boundaries back to absolute indices in the full array
    abs_boundaries = [int(finite_idx[b]) for b in boundaries] or [0]

    # 2-5. per-segment cleaning, baselines, monitoring
    segment_specs = []  # (start, end, hampel_local, baseline, monitor_results)
    prev_centre = None
    prev_sigma = None
    for si, start in enumerate(abs_boundaries):
        end = abs_boundaries[si + 1] if si + 1 < len(abs_boundaries) else len(values)
        seg_values = values[start:end]
        seg_times = times[start:end]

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
            previous_centre=prev_centre,
            previous_sigma=prev_sigma,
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
                "times": seg_times,
            }
        )
        if state["centre"] is not None and state["sigma_mr"] is not None:
            # predecessor for the next boundary: last clean centre value and
            # this segment's sigma (carry per design D3)
            prev_sigma = state["sigma_mr"]
            last_clean = [
                float(v)
                for v, ok in zip(clean_for_baseline, hampel_local)
                if ok and not np.isnan(v)
            ]
            if last_clean:
                prev_centre = last_clean[-1]

    # noise changes across consecutive segments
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

    # 6. persist — rebuild segments and signals; update points
    series.segments.all().delete()
    series.signals.all().delete()

    points = {p.pk: p for p in models.SpcPoint.objects.filter(series=series)}
    segment_rows = []
    segment_for_range = {}
    for si, spec in enumerate(segment_specs):
        state = spec["state"]
        status = models.SpcSegment.STATUS_CONFIRMED
        if state["mode"] == "provisional":
            status = models.SpcSegment.STATUS_PROVISIONAL
        segment = models.SpcSegment(
            series=series,
            valid_from=spec["times"][0][1],
            valid_to=spec["times"][-1][1],
            source=(
                models.SpcSegment.SOURCE_INITIAL
                if si == 0
                else models.SpcSegment.SOURCE_CHANGE_POINT
            ),
            centre=state["centre"],
            sigma_mr=state["sigma_mr"],
            n_points=state["n_points"],
            status=status,
        )
        segment_rows.append(segment)
        segment_for_range[spec["start"]] = segment
    models.SpcSegment.objects.bulk_create(segment_rows)

    signal_rows = []
    point_updates = []
    noise_marked = 0
    for si, spec in enumerate(segment_specs):
        segment = segment_for_range[spec["start"]]
        state = spec["state"]
        for local_i, global_i in enumerate(range(spec["start"], spec["end"])):
            point = points[point_ids[global_i]]
            keep = bool(spec["hampel"][local_i])
            if not keep and not point.filtered:
                # Flag hampel outliers but RETAIN the value: statistics exclude
                # them via the flag (passed as NaN in-memory), and keeping the
                # stored value keeps recompute idempotent — pass 2 must see the
                # same input data as pass 1.
                point.filtered = True
                point.filter_reason = "hampel outlier"
            point.segment = segment
            monitor = spec["monitor"][local_i] if spec["monitor"] else None
            if monitor is not None:
                point.ewma = monitor["ewma"]
                point.cusum_pos = monitor["cusum_plus"]
                point.cusum_neg = monitor["cusum_minus"]
                point.provisional = state["mode"] in ("provisional", "reestimated")
            point_updates.append(point)

            noise_here = (
                si in noise_flagged and local_i == 0 and state["centre"] is not None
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
                noise_marked += 1
            if not outcomes:
                continue
            signal_rows.append(
                models.SpcSignal(
                    series=series,
                    point=point,
                    work_completed=point.work_completed,
                    rule_outcomes=outcomes,
                    status=status,
                    noise_changed=bool(outcomes.get("noise_changed")),
                )
            )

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
    if signal_rows:
        models.SpcSignal.objects.bulk_create(signal_rows, batch_size=2000)

    return {
        "segments": len(segment_rows),
        "points": len(point_updates),
        "signals": len(signal_rows),
        "noise": noise_marked,
    }
