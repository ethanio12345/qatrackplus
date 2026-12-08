"""Read-only measurement of candidate daily amber rules (task 2.4, design D3).

Measures each candidate rule's amber rate over a trailing window against the
budget (mean ≤ ``--budget-mean`` % of eligible daily series per data-day, no
single day above ``--budget-max`` %) and prints a per-rule verdict table.
The population is the clinical lane's daily-tier series — exactly the series
the recorded rule colours on the dashboard.

A series is *eligible* on a data-day when it has at least one non-filtered
session that day, and *amber* when its latest session that day satisfies the
rule — consecutive-session rules look back through earlier sessions at the
series' own cadence (any gap between sessions counts; the daily-constancy
array ran 1–2 sessions per week until mid-October 2026, design D3), with a
lookback buffer before the window so edge sessions see their predecessors.

Candidate rules (design D3):

=============== =====================================================
any_signal      any stored signal on the session's point
limits_cusum_xN beyond-limits or CUSUM breach on each of the latest N
                consecutive sessions
z2              |z| > 2 on the session (z recomputed from the stored
                value against the settled segment baseline valid at the
                time — the engine stores outcomes, not z)
=============== =====================================================

Read-only: nothing is written; the winning rule is recorded by hand under
``dashboard.amber_rule`` in ``scope.yaml`` (with its measured rate and
date), which ``scope.amber_rule()`` then serves to the clinical service.
"""

import datetime
import json
import statistics
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.utils import timezone

from qatrack.spc import models
from qatrack.spc.services.lanes import lane_series_pks

#: the candidate rules, in presentation order (design D3)
CANDIDATE_RULES = (
    ("any_signal", "any_signal", 1),
    ("limits_cusum_x1", "limits_cusum", 1),
    ("z2", "z2", 1),
    ("limits_cusum_x2", "limits_cusum", 2),
    ("limits_cusum_x3", "limits_cusum", 3),
)

#: how far before the window the consecutive-session lookback reaches;
#: covers the irregular daily-constancy cadence (design D3: three absent
#: weeks must not break the x2/x3 lookback at the window edge)
DEFAULT_LOOKBACK_DAYS = 60


def _session_breach(row):
    """Beyond-limits or CUSUM breach on one session's stored signal."""
    sig = row["signal"]
    outcomes = (sig.rule_outcomes or {}) if sig is not None else {}
    return bool(outcomes.get("beyond_limits") or outcomes.get("cusum_breach"))


class Command(BaseCommand):
    help = (
        "Measure candidate daily amber rules against the budget (read-only, design D3)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=180,
            help="trailing window in days (default 180, matching the D3 measurement)",
        )
        parser.add_argument(
            "--lane",
            default="clinical",
            help="lane whose daily-tier series are the population (default clinical)",
        )
        parser.add_argument(
            "--lookback-days",
            type=int,
            default=DEFAULT_LOOKBACK_DAYS,
            help="session lookback before the window for consecutive rules",
        )
        parser.add_argument(
            "--rule",
            action="append",
            choices=[name for name, _k, _n in CANDIDATE_RULES],
            help="measure only this rule (repeatable; default: all candidates)",
        )
        parser.add_argument(
            "--budget-mean",
            type=float,
            default=5.0,
            help="budget: max mean amber %% per data-day (default 5.0)",
        )
        parser.add_argument(
            "--budget-max",
            type=float,
            default=10.0,
            help="budget: max single-day amber %% (default 10.0)",
        )
        parser.add_argument("--json", action="store_true", help="JSON output")

    def handle(self, *args, **options):
        now = timezone.now()
        start = now - datetime.timedelta(days=options["days"])
        lookback_start = start - datetime.timedelta(days=options["lookback_days"])

        wanted = set(options["rule"] or [name for name, _k, _n in CANDIDATE_RULES])
        rules = [(n, k, c) for n, k, c in CANDIDATE_RULES if n in wanted]

        series = list(
            models.SpcSeries.objects.filter(
                pk__in=lane_series_pks(options["lane"]), tier="daily", enabled=True
            ).select_related("unit")
        )
        if not series:
            self.stdout.write("no daily-tier series in the lane — nothing to measure")
            return

        sessions, unit_by_series = self._load_sessions(series, lookback_start, now)
        z_by_point = self._z_scores(sessions) if "z2" in wanted else {}

        reports = [
            self._report(
                name, self._measure(sessions, kind, cons, z_by_point, start), options
            )
            for name, kind, cons in rules
        ]

        if options["json"]:
            self.stdout.write(json.dumps(reports, indent=2, default=str))
            return
        self._table(reports, options["days"], series, sessions, unit_by_series, options)

    # ------------------------------------------------------------- loading

    def _load_sessions(self, series, lookback_start, now):
        """Sessions oldest-first per series: (date, point_id, value, signal).

        Every non-filtered point of the series counts as a session — the
        measurement works from stored points/signals, not source instances,
        so derived (instance-less) series participate like any other.
        """
        unit_by_series = {s.pk: s.unit_id for s in series}
        signals = {
            sig.point_id: sig
            for sig in models.SpcSignal.objects.filter(
                series_id__in=unit_by_series,
                work_completed__range=(lookback_start, now),
            )
        }
        sessions = defaultdict(list)
        rows = (
            models.SpcPoint.objects.filter(
                series_id__in=unit_by_series,
                work_completed__range=(lookback_start, now),
                filtered=False,
            )
            .order_by("series_id", "work_completed", "id")
            .values_list("pk", "series_id", "work_completed", "value_clean")
        )
        for pk, series_id, work_completed, value in rows:
            sessions[series_id].append(
                {
                    "date": timezone.localtime(work_completed).date(),
                    "work_completed": work_completed,
                    "point_id": pk,
                    "value": value,
                    "signal": signals.get(pk),
                }
            )
        return dict(sessions), unit_by_series

    def _z_scores(self, sessions):
        """|z| per point against the settled segment baseline valid at the time."""
        z = {}
        segments = defaultdict(list)
        for series_id, valid_from, centre, sigma in (
            models.SpcSegment.objects.exclude(centre__isnull=True)
            .order_by("series_id", "valid_from")
            .values_list("series_id", "valid_from", "centre", "sigma_mr")
        ):
            segments[series_id].append((valid_from, centre, sigma))
        for series_id, rows in sessions.items():
            segs = segments.get(series_id, [])
            if not segs:
                continue
            idx = 0
            for row in rows:
                while idx + 1 < len(segs) and segs[idx + 1][0] <= row["work_completed"]:
                    idx += 1
                _valid_from, centre, sigma = segs[idx]
                if row["value"] is None or not sigma:
                    continue
                z[row["point_id"]] = (row["value"] - centre) / sigma
        return z

    # ------------------------------------------------------------ measuring

    def _breaches(self, sessions, kind, consecutive, z_by_point):
        """{series_pk: [bool per session]} — does each session satisfy the rule?"""
        out = {}
        for series_pk, rows in sessions.items():
            flags = []
            for i, row in enumerate(rows):
                if kind == "any_signal":
                    flags.append(row["signal"] is not None)
                elif kind == "z2":
                    z = z_by_point.get(row["point_id"])
                    flags.append(z is not None and abs(z) > 2)
                else:  # limits_cusum
                    if consecutive == 1:
                        flags.append(_session_breach(row))
                    else:
                        window = rows[max(0, i - consecutive + 1) : i + 1]
                        flags.append(
                            len(window) == consecutive
                            and all(_session_breach(r) for r in window)
                        )
            out[series_pk] = flags
        return out

    def _measure(self, sessions, kind, consecutive, z_by_point, start):
        """Per-data-day amber rates for one rule inside the window.

        Returns raw per-day rates plus the *populated* subset (days with at
        least a quarter of the median day's eligible series, floor 20): a
        percentage budget is meaningless at single-digit denominators — a
        2/12 day breaches any cap below 16.7% by granularity alone — so the
        verdict guards the populated-day worst while the raw worst stays
        reported for transparency.
        """
        flags = self._breaches(sessions, kind, consecutive, z_by_point)
        eligible = defaultdict(int)
        amber = defaultdict(int)
        for series_pk, rows in sessions.items():
            last_by_date = {}
            for row, flag in zip(rows, flags[series_pk]):
                if row["work_completed"] >= start:
                    last_by_date[row["date"]] = flag  # rows are oldest-first
            for date, flag in last_by_date.items():
                eligible[date] += 1
                if flag:
                    amber[date] += 1
        rates = {
            date: (100.0 * amber[date] / eligible[date] if eligible[date] else 0.0)
            for date in eligible
        }
        if eligible:
            threshold = max(20, int(0.25 * statistics.median(eligible.values())))
            populated = {
                date: rate
                for date, rate in rates.items()
                if eligible[date] >= threshold
            }
        else:
            threshold, populated = 0, {}
        return {
            "rates": rates,
            "populated_rates": populated,
            "populated_threshold": threshold,
            "eligible": dict(eligible),
            "amber": dict(amber),
        }

    # ------------------------------------------------------------- reporting

    def _report(self, name, measured, options):
        rates = list(measured["rates"].values())
        if not rates:
            return {"rule": name, "data_days": 0, "verdict": "no data"}
        mean = statistics.mean(rates)
        p90 = statistics.quantiles(rates, n=10)[8] if len(rates) >= 2 else rates[0]
        worst_day = max(measured["rates"], key=measured["rates"].get)
        worst = measured["rates"][worst_day]
        # the budget verdict uses the populated-day worst (see _measure);
        # falls back to the raw worst when every day is sparse
        if measured["populated_rates"]:
            populated_rates = list(measured["populated_rates"].values())
            populated_worst_day = max(
                measured["populated_rates"], key=measured["populated_rates"].get
            )
            populated_worst = measured["populated_rates"][populated_worst_day]
            populated_mean = statistics.mean(populated_rates)
        else:
            populated_worst_day, populated_worst, populated_mean = (
                worst_day,
                worst,
                mean,
            )
        ok = mean <= options["budget_mean"] and populated_worst <= options["budget_max"]
        return {
            "rule": name,
            "data_days": len(rates),
            "eligible_median": statistics.median(list(measured["eligible"].values())),
            "mean_pct": round(mean, 2),
            "populated_mean_pct": round(populated_mean, 2),
            "p90_pct": round(p90, 2),
            "worst_day_pct": round(worst, 2),
            "worst_day": str(worst_day),
            "worst_day_amber": measured["amber"].get(worst_day, 0),
            "worst_day_eligible": measured["eligible"].get(worst_day, 0),
            "populated_worst_pct": round(populated_worst, 2),
            "populated_worst_day": str(populated_worst_day),
            "populated_days": len(measured["populated_rates"]),
            "populated_threshold": measured["populated_threshold"],
            "budget_mean_pct": options["budget_mean"],
            "budget_max_pct": options["budget_max"],
            "verdict": "within budget" if ok else "REJECTED",
        }

    def _table(self, reports, window_days, series, sessions, unit_by_series, options):
        w = self.stdout.write
        w(
            f"Amber-rate measurement — {options['lane']} lane, trailing {window_days} days"
        )
        w(
            f"population: {len(series)} daily-tier series "
            f"({sum(len(rows) for rows in sessions.values())} sessions in window+lookback)"
        )
        w(
            f"budget: mean <= {options['budget_mean']}%, no day > {options['budget_max']}%"
        )
        w("")
        header = (
            f"{'rule':<18}{'days':>6}{'med elig':>10}{'mean %':>8}{'p90 %':>8}"
            f"{'worst %':>9}{'pop worst':>10}{'worst day':>12}  verdict"
        )
        w(header)
        w("-" * len(header))
        for r in reports:
            if r.get("data_days") == 0:
                w(
                    f"{r['rule']:<18}{'—':>6}{'—':>10}{'—':>8}{'—':>8}{'—':>9}{'—':>10}{'—':>12}  no data"
                )
                continue
            raw = f"{r['worst_day_pct']:.1f} ({r['worst_day_amber']}/{r['worst_day_eligible']})"
            w(
                f"{r['rule']:<18}{r['data_days']:>6}{r['eligible_median']:>10}"
                f"{r['mean_pct']:>8}{r['p90_pct']:>8}{raw:>9}"
                f"{r['populated_worst_pct']:>10}{r['populated_worst_day']:>12}  {r['verdict']}"
            )
        w("")
        winners = [r for r in reports if r.get("verdict") == "within budget"]
        if winners:
            w(
                "within budget: "
                + ", ".join(r["rule"] for r in winners)
                + " — confirm the recorded rule (limits_cusum_x2) is among them"
            )
        else:
            w("no candidate fits the budget — revisit the rule design")
