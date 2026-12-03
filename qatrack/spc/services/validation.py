"""Retrospective validation suite (change spc-engine, task 7.1).

One read-only analysis pass over the live SPC state, producing the evidence
the shadow sign-off (7.3) needs:

1. **Positive controls** — every imported Check.xml re-baseline SHOULD have
   left a segment boundary at its date in the affected series (the machine
   genuinely re-baselined there). Reports per-event hit rates.
2. **Known episodes** — the historically known Outback (OBK15) and LA524
   output-breach episodes must be FLAGGED (action periods exist), and the
   decommissioned LA512/LA414 outlier hazards (99999s etc.) must be
   FILTERED (physical-range counts > 0, none reaching statistics).
3. **False-alarm rate** — inferred candidates per machine-month on the
   registry (target < 1 per machine-month; the alert layer adds red/amber
   state counts for context).
4. **Backtest table** — per method and horizon, aggregated from the
   persisted per-series backtest scores.

The command ``spc_validate`` renders this as a markdown report (stdout +
``pdf/spc_validate_report.md``). Purely read-only.
"""

import datetime
import logging
from collections import defaultdict

from django.db.models import Q
from django.utils import timezone

from qatrack.spc import models

logger = logging.getLogger("qatrack")

#: units with institutional-knowledge episodes the suite must see flagged
#: (matched with icontains — production unit names carry serial suffixes,
#: e.g. "LA524: H196713", "Outback: H192362")
EPISODE_UNITS = ("Outback", "LA524")
#: decommissioned units whose outlier hazards must be filtered
FILTERED_UNITS = ("LA512", "LA414")
FALSE_ALARM_TARGET_PER_MONTH = 1.0
#: boundary-window half-width by tier: daily points are ~1/day so a tight
#: window works; monthly points land up to ~a month after the event
CONTROL_WINDOW_DAYS_DAILY = 3
CONTROL_WINDOW_DAYS_MONTHLY = 35
#: anything at or beyond this magnitude is an outlier hazard (99999-style)
HAZARD_THRESHOLD = 1e4


def positive_controls():
    """Per re-baseline event: two independent evidence lines.

    * **FK-linked boundaries** — the Check.xml import records a segment
      boundary per affected series it re-baselined (``SpcSegment.event``).
    * **Change-point corroboration** — a segment of any source begins within
      a tier-aware window of the event date in the affected series (daily
      ±3 d; monthly ±35 d, since a monthly point lands up to a month later).
    """
    events = models.SpcEvent.objects.filter(
        type=models.SpcEvent.TYPE_MPC_REBASELINE,
        status=models.SpcEvent.STATUS_CONFIRMED,
    ).prefetch_related("affected_series", "segments")
    results = []
    fk_hits = cp_hits = 0
    n_rows = 0
    n_no_data = 0
    n_with_data = 0
    for event in events:
        linked_series = {seg.series_id for seg in event.segments.all()}
        n_series = 0
        fk = 0
        cp = 0
        no_data = 0
        for series in event.affected_series.all():
            n_series += 1
            n_rows += 1
            window = (
                CONTROL_WINDOW_DAYS_DAILY
                if series.tier == models.SpcSeries.TIER_DAILY
                else CONTROL_WINDOW_DAYS_MONTHLY
            )
            lo = event.date - datetime.timedelta(days=window)
            hi = event.date + datetime.timedelta(days=window)
            # a series with no data near the event cannot show a boundary —
            # the family-broad scoping includes many such rows; they belong
            # to the denominator only for coverage, never for the hit rate
            has_data = series.points.filter(
                work_completed__date__gte=lo, work_completed__date__lte=hi
            ).exists()
            if not has_data:
                no_data += 1
                n_no_data += 1
                continue
            n_with_data += 1
            if series.id in linked_series:
                fk += 1
            if series.segments.filter(
                valid_from__date__gte=lo, valid_from__date__lte=hi
            ).exists():
                cp += 1
        fk_hits += fk
        cp_hits += cp
        if n_series:
            results.append(
                {
                    "event": event,
                    "n_series": n_series,
                    "no_data_in_window": no_data,
                    "fk_linked": fk,
                    "change_point_near": cp,
                }
            )
    fk_rate = (fk_hits / n_with_data) if n_with_data else None
    cp_rate = (cp_hits / n_with_data) if n_with_data else None
    return results, fk_rate, cp_rate, n_rows, n_no_data


def known_episodes():
    """Episodes the department knows about, and hazard filtering.

    Unit names are matched with icontains (production names carry serial
    suffixes). A decommissioned unit with no SPC series is out of scope —
    vacuously safe, reported as such rather than as a CHECK failure.
    """
    episode_report = []
    for unit_name in EPISODE_UNITS:
        action_series = (
            models.SpcSignal.objects.filter(
                status="action", series__unit__name__icontains=unit_name
            )
            .values("series__name")
            .distinct()
            .count()
        )
        episode_report.append(
            {
                "unit": unit_name,
                "series_with_action": action_series,
                "flagged": action_series > 0,
            }
        )
    filtered_report = []
    for unit_name in FILTERED_UNITS:
        n_series = models.SpcSeries.objects.filter(
            unit__name__icontains=unit_name
        ).count()
        n = models.SpcPoint.objects.filter(
            filtered=True,
            filter_reason__icontains="range",
            series__unit__name__icontains=unit_name,
        ).count()
        reaching_stats = models.SpcPoint.objects.filter(
            filtered=False,
            value_clean__isnull=False,
            series__unit__name__icontains=unit_name,
            value_clean__gte=HAZARD_THRESHOLD,
        ).count()
        if n_series == 0:
            status = "out_of_scope"  # no SPC series: vacuously safe
        elif n > 0 and reaching_stats == 0:
            status = "filtered"
        else:
            status = "check"
        filtered_report.append(
            {
                "unit": unit_name,
                "n_series": n_series,
                "range_filtered": n,
                "hazards_reaching_statistics": reaching_stats,
                "status": status,
            }
        )
    # system-wide: the physical-range filter is the mechanism that keeps
    # 99999-style hazards out of statistics — verify globally
    global_hazards = (
        models.SpcPoint.objects.filter(
            filtered=False,
            value_clean__isnull=False,
        )
        .filter(
            Q(value_clean__gte=HAZARD_THRESHOLD) | Q(value_clean__lte=-HAZARD_THRESHOLD)
        )
        .count()
    )
    global_range_filtered = models.SpcPoint.objects.filter(
        filtered=True, filter_reason__icontains="range"
    ).count()
    return episode_report, filtered_report, global_hazards, global_range_filtered


def false_alarm_rate():
    """Inferred candidates per machine-month across the registry."""
    events = models.SpcEvent.objects.filter(
        status=models.SpcEvent.STATUS_CANDIDATE,
        source=models.SpcEvent.SOURCE_INFERRED,
    ).select_related("unit")
    per_unit_months = defaultdict(set)
    counts = defaultdict(int)
    for event in events:
        per_unit_months[event.unit_id].add((event.date.year, event.date.month))
        counts[event.unit_id] += 1
    now = timezone.localdate()
    now_month = (now.year, now.month)
    rates = {}
    for unit_id, months in per_unit_months.items():
        earliest = min(months)
        span = max(
            1,
            (now_month[0] - earliest[0]) * 12 + now_month[1] - earliest[1] + 1,
        )
        rates[unit_id] = counts[unit_id] / span
    worst = max(rates.values()) if rates else 0.0
    return {
        "n_candidates": sum(counts.values()),
        "units_with_candidates": len(rates),
        "worst_unit_rate_per_month": worst,
        "target": FALSE_ALARM_TARGET_PER_MONTH,
        "meets_target": worst < FALSE_ALARM_TARGET_PER_MONTH,
        # zero candidates means the inference pass has not run since the
        # last realignment (or everything was dismissed) — a vacuous pass,
        # noted honestly rather than claimed as a low false-alarm rate
        "inference_has_run": bool(counts),
    }


def backtest_table():
    """Per-method, per-horizon mean scores aggregated over persisted series."""
    agg = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0]))
    selected = defaultdict(int)
    for row in models.SpcForecast.objects.exclude(backtest=None).iterator():
        if row.selection and row.selection.get("method"):
            selected[row.selection["method"]] += 1
        for name, rec in (row.backtest or {}).items():
            for horizon, stats in rec.get("per_horizon", {}).items():
                slot = agg[name][horizon]
                slot[0] += stats.get("rmse", 0.0)
                slot[1] += stats.get("winkler", 0.0)
                slot[2] += 1
    table = {}
    for name, horizons in agg.items():
        table[name] = {
            horizon: {
                "mean_rmse": total[0] / total[2] if total[2] else None,
                "mean_winkler": total[1] / total[2] if total[2] else None,
                "n_series": total[2],
            }
            for horizon, total in sorted(horizons.items())
        }
    return {"methods": table, "selection_counts": dict(selected)}


def run_validation():
    """The whole suite; returns the report dict (also rendered by the
    ``spc_validate`` command)."""
    controls, fk_rate, cp_rate, n_rows, n_no_data = positive_controls()
    episodes, filtered, global_hazards, global_range = known_episodes()
    far = false_alarm_rate()
    backtest = backtest_table()
    return {
        "generated_at": timezone.now(),
        "positive_controls": {
            "events": len(controls),
            "affected_rows": n_rows,
            "rows_without_data": n_no_data,
            "fk_linked_rate": fk_rate,
            "change_point_rate": cp_rate,
            "per_event": [
                {
                    "date": str(r["event"].date),
                    "check_type": r["event"].check_type,
                    "n_series": r["n_series"],
                    "no_data_in_window": r["no_data_in_window"],
                    "fk_linked": r["fk_linked"],
                    "change_point_near": r["change_point_near"],
                }
                for r in controls
            ],
        },
        "known_episodes": episodes,
        "hazard_filtering": filtered,
        "global_hazards_reaching_stats": global_hazards,
        "global_range_filtered": global_range,
        "false_alarm_rate": far,
        "backtest": backtest,
    }


def render_report(report):
    """Markdown rendering of the validation report."""
    lines = ["# SPC retrospective validation", ""]
    lines.append(f"Generated {report['generated_at']:%Y-%m-%d %H:%M}")
    pc = report["positive_controls"]
    if pc["events"] and pc["fk_linked_rate"] is not None:
        lines.append(
            f"\n## Positive controls (Check.xml re-baselines)\n\n"
            f"{pc['events']} events, {pc['affected_rows']} affected-series rows "
            f"({pc['rows_without_data']} have no data in the event window — "
            f"family-broad scoping; excluded from the hit rates).\n\n"
            f"Rates over rows WITH data near the event:\n\n"
            f"- Import-recorded boundaries (segment FK): "
            f"**{pc['fk_linked_rate']:.1%}**\n"
            f"- Change-point corroboration (tier-aware window): "
            f"**{pc['change_point_rate']:.1%}**"
        )
    else:
        lines.append("\n## Positive controls\n\nNo confirmed re-baseline events.")
    lines.append("\n## Known episodes\n")
    for ep in report["known_episodes"]:
        lines.append(
            f"- {ep['unit']}: {'FLAGGED' if ep['flagged'] else 'NOT FLAGGED'} "
            f"({ep['series_with_action']} series with action signals)"
        )
    lines.append("\n## Hazard filtering\n")
    for hf in report["hazard_filtering"]:
        detail = {
            "out_of_scope": "no SPC series (out of scope — vacuously safe)",
            "filtered": "range-filtered, none reached statistics",
            "check": "CHECK — hazards may be reaching statistics",
        }[hf["status"]]
        lines.append(
            f"- {hf['unit']}: {hf['range_filtered']} range-filtered, "
            f"{hf['hazards_reaching_statistics']} reached statistics — {detail}"
        )
    lines.append(
        f"\nSystem-wide: {report['global_range_filtered']} points range-filtered, "
        f"{report['global_hazards_reaching_stats']} hazards (|value| ≥ 1e4) in clean statistics."
    )
    far = report["false_alarm_rate"]
    note = (
        ""
        if far["inference_has_run"]
        else " (no inferred candidates exist — the inference pass has not "
        "run since the last realignment, so this is a vacuous pass, not a "
        "measured false-alarm rate)"
    )
    lines.append(
        f"\n## False-alarm rate\n\n{far['n_candidates']} candidates over "
        f"{far['units_with_candidates']} units; worst unit {far['worst_unit_rate_per_month']:.2f}/month "
        f"(target < {far['target']}: {'MET' if far['meets_target'] else 'NOT MET'}){note}"
    )
    bt = report["backtest"]
    if bt["methods"]:
        lines.append("\n## Backtest table (mean per series)\n")
        for method, horizons in sorted(bt["methods"].items()):
            for horizon, stats in horizons.items():
                lines.append(
                    f"- {method} @{horizon}d: RMSE {stats['mean_rmse']:.4g}, "
                    f"Winkler {stats['mean_winkler']:.4g} (n={stats['n_series']})"
                )
        if bt["selection_counts"]:
            lines.append(
                "\nSelections: "
                + ", ".join(
                    f"{m} ×{n}" for m, n in sorted(bt["selection_counts"].items())
                )
            )
    else:
        lines.append(
            "\n## Backtest table\n\nNo persisted backtest scores yet — the "
            "weekly selection pass has not run (populated once spc_nightly "
            "runs after rollout)."
        )
    return "\n".join(lines) + "\n"
