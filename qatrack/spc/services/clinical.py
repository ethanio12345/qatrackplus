"""Clinical status derivation (change spc-clinical-boards, tasks 2.3/2.5, D2/D3).

Maps the engine's stored state to the MPPG 8.b clinical vocabulary:

* **monthly-tier series** — red/amber/green come from the latest instance's
  imported myQA verdict (``pass_fail``): red beyond the action limit, amber
  in the warning range, green within tolerance. Stored verdicts are never
  recomputed from band numbers (D2).
* **daily-tier series** — the source has no warning tier, so amber comes
  from the statistical normal range under the measured rule
  ``limits_cusum_x2`` (D3): each of the latest TWO consecutive sessions
  carries a beyond-limits or CUSUM breach signal, labelled statistical
  wherever shown. Trend alone never colours a series red.
* **guards** — a degenerate (zero-width) tolerance band or a not-applicable
  latest reading shows not-applicable instead of a computed breach; series
  with no points at all show no-data.
* **duration** — consecutive sessions in the warning range (amber or red),
  counted in sessions at the series' own cadence, not calendar days.
* **history** — earlier flags are demoted to a trailing-90-day count; the
  displayed state is the latest instance/point only.
* **staleness** — an instrument with no reading within its expected cadence
  (7 d for daily/weekly tiers, 45 d for monthly/quarterly) is flagged stale
  so its last-known values can be shown with their as-of date.

Batched: :func:`clinical_statuses` takes a series iterable and resolves
everything in a handful of queries.
"""

import datetime
from collections import defaultdict
from dataclasses import dataclass, field

from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.spc import models
from qatrack.spc.scope import amber_rule

#: stored signal rules that count as a statistical breach (the measured
#: ``limits_cusum_x2`` amber rule; design D3)
BREACH_RULES = ("beyond_limits", "cusum_breach")

#: cadence-aware staleness windows per tier (days)
STALE_AFTER = {
    "daily": 7,
    "weekly": 7,
    "monthly": 45,
    "quarterly": 45,
}

#: instance verdicts that put a monthly-tier series in the warning range or
#: beyond the action limit
VERDICT_AMBER = "tolerance"
VERDICT_RED = "action"

#: instance verdicts that read as not-applicable (no usable band / not done)
VERDICT_NOT_APPLICABLE = ("no_tol", "not_done")

STATE_GREEN = "green"
STATE_AMBER = "amber"
STATE_RED = "red"
STATE_NOT_APPLICABLE = "not_applicable"
STATE_NO_DATA = "no_data"

SOURCE_MYQA = "myQA"
SOURCE_STATISTICAL = "statistical"
SOURCE_NONE = ""

#: how many trailing points the duration walk inspects
_DURATION_LOOKBACK = 30

#: an amber younger than this many consecutive sessions is acute (spc-
#: triage-recalibration D2); held longer with no trend it is chronic — a
#: band/baseline problem, not an alarm
ACUTE_SESSIONS = 3


def classify_acuity(status, forecast_state=None):
    """'acute' | 'chronic' | None for a ClinicalStatus.

    Acute: red (always headline — beyond the myQA action limit), or amber
    that is new (within :data:`ACUTE_SESSIONS` consecutive sessions) or
    carries a trending forecast state (amber/red). Chronic: amber held
    longer than the acute window with a flat trend — the level is stable
    but out of band, so the fix is a band/reference decision, not a page.
    """
    state = getattr(status, "state", "")
    if state == STATE_RED:
        return "acute"
    if state != STATE_AMBER:
        return None
    trending = forecast_state in (
        models.SpcForecast.STATE_AMBER,
        models.SpcForecast.STATE_RED,
    )
    duration = getattr(status, "duration_sessions", 0) or 0
    if trending or duration <= ACUTE_SESSIONS:
        return "acute"
    return "chronic"


@dataclass
class ClinicalStatus:
    """One series' clinical state with its supporting evidence."""

    state: str = STATE_NO_DATA
    source: str = SOURCE_NONE
    as_of: datetime.datetime | None = None
    duration_sessions: int = 0
    flags_90d: int = 0
    stale: bool = False
    stale_after_days: int | None = None
    verdict: str | None = None
    reasons: list = field(default_factory=list)


def _is_zero_width(tol):
    """True when the band admits effectively a single value."""
    if tol is None:
        return False
    present = [
        float(v)
        for v in (tol.act_low, tol.tol_low, tol.tol_high, tol.act_high)
        if v is not None
    ]
    return bool(present) and all(abs(v) < 1e-12 for v in present)


def _signal_breaches(signals_by_point, point_ids):
    """Do the given points carry a beyond-limits/CUSUM breach signal?"""
    out = {}
    for pid in point_ids:
        sig = signals_by_point.get(pid)
        outcomes = (sig.rule_outcomes or {}) if sig is not None else {}
        out[pid] = any(outcomes.get(rule) for rule in BREACH_RULES)
    return out


def _zero_width_map(series_list):
    """{series.pk: bool} — is the series' (unit, test) UTI band degenerate?"""
    pairs = {(s.unit_id, s.test_id): s.pk for s in series_list if s.test_id}
    out = {}
    if not pairs:
        return out
    utis = qa_models.UnitTestInfo.objects.filter(
        unit_id__in={u for u, _t in pairs},
        test_id__in={t for _u, t in pairs},
    ).select_related("tolerance")
    tol_by_pair = {(uti.unit_id, uti.test_id): uti.tolerance for uti in utis}
    for pair, series_pk in pairs.items():
        out[series_pk] = _is_zero_width(tol_by_pair.get(pair))
    return out


def _daily_rule():
    """The configured daily statistical amber rule (design D3).

    Returns ``(kind, consecutive)``: ``kind`` is one of ``any_signal``,
    ``limits_cusum`` or ``z2``; ``consecutive`` the number of consecutive
    breaching sessions required. The measured default is
    ``limits_cusum_x2``; the record under ``dashboard.amber_rule`` wins.
    """
    record = amber_rule()
    rule = record.get("rule", "limits_cusum_x2")
    if rule == "any_signal":
        return "any_signal", 1
    if rule == "z2":
        # z2 = 2σ band; the engine stores signals, not z-scores, so a
        # beyond-limits/CUSUM breach is the closest stored equivalent
        return "limits_cusum", 1
    return "limits_cusum", record.get("consecutive", 2)


def _daily_predicate(kind, breaches_by_point, any_signal_by_point):
    """Does a point satisfy the daily statistical amber rule?

    ``limits_cusum`` (the measured ``limits_cusum_x2`` default, design D3):
    the point carries a beyond-limits or CUSUM breach signal.
    ``any_signal``: the point carries any signal at all.
    """
    if kind == "any_signal":
        return lambda pid: any_signal_by_point.get(pid, False)
    return lambda pid: breaches_by_point.get(pid, False)


def clinical_statuses(series_list, now=None):
    """Clinical state per series.

    Returns ``{series.pk: ClinicalStatus}``. ``now`` defaults to now; tests
    pass a fixed instant.
    """
    now = now or timezone.now()
    cutoff_90 = now - datetime.timedelta(days=90)
    series_list = [s for s in series_list]
    statuses = {
        s.pk: ClinicalStatus(stale_after_days=STALE_AFTER.get(s.tier, 7))
        for s in series_list
    }

    if not series_list:
        return statuses

    series_ids = [s.pk for s in series_list]

    # One window query: every point of the tracked series set in the
    # trailing 90 days, newest first per series (indexed on
    # (series, work_completed)).
    window_points = defaultdict(list)
    for sid, pid, wc, tid in (
        models.SpcPoint.objects.filter(
            series_id__in=series_ids,
            test_instance__isnull=False,
            work_completed__gte=cutoff_90,
        )
        .order_by("series_id", "-work_completed", "-id")
        .values_list("series_id", "id", "work_completed", "test_instance_id")
    ):
        window_points[sid].append((pid, wc, tid))

    # The latest point per series — usually inside the window; series with
    # NO window rows are stale anyway and get one cheap query each for the
    # exact as-of date (a series holding no points at all stays no-data).
    latest_points = {}
    for sid in series_ids:
        if window_points[sid]:
            latest_points[sid] = window_points[sid][0]
    stale_candidates = [s for s in series_list if s.pk not in latest_points]
    for sid, pid, wc, tid in (
        models.SpcPoint.objects.filter(
            series_id__in=[s.pk for s in stale_candidates],
            test_instance__isnull=False,
        )
        .order_by("series_id", "-work_completed", "-id")
        .values_list("series_id", "id", "work_completed", "test_instance_id")
    ):
        latest_points.setdefault(sid, (pid, wc, tid))

    # signals for every point seen in any window
    all_point_ids = [pid for rows in window_points.values() for (pid, _w, _t) in rows]
    signals_by_point = {
        sig.point_id: sig
        for sig in models.SpcSignal.objects.filter(point_id__in=all_point_ids)
    }
    breaches_by_point = _signal_breaches(
        signals_by_point,
        all_point_ids,
    )
    any_signal_by_point = {pid: (pid in signals_by_point) for pid in all_point_ids}

    # verdicts for monthly-tier points (via the points' source instances)
    ti_ids = [
        tid
        for rows in window_points.values()
        for (_pid, _w, tid) in rows
        if tid is not None
    ]
    verdicts = dict(
        qa_models.TestInstance.objects.filter(pk__in=ti_ids).values_list(
            "pk", "pass_fail"
        )
    )
    skipped_tis = set(
        qa_models.TestInstance.objects.filter(pk__in=ti_ids, skipped=True).values_list(
            "pk", flat=True
        )
    )

    zero_width = _zero_width_map(series_list)

    # the daily statistical amber rule is configuration, resolved once (D3)
    daily_kind, daily_consecutive = _daily_rule()
    daily_flag = _daily_predicate(daily_kind, breaches_by_point, any_signal_by_point)

    for series in series_list:
        status = statuses[series.pk]
        monthly_cadence = series.tier in ("monthly", "quarterly")
        rows = window_points[series.pk]
        latest = latest_points.get(series.pk)

        if not rows or latest is None:
            status.state = STATE_NO_DATA
            status.stale = True
            continue

        _pid_latest, as_of, tid_latest = latest
        status.as_of = as_of
        if status.stale_after_days is not None:
            age = now - as_of
            status.stale = age > datetime.timedelta(days=status.stale_after_days)

        if zero_width.get(series.pk):
            status.state = STATE_NOT_APPLICABLE
            status.reasons.append("zero-width tolerance band")
            continue

        # --- state from the LATEST session only ---------------------------
        if monthly_cadence:
            verdict = verdicts.get(tid_latest)
            skipped = tid_latest in skipped_tis
            status.verdict = verdict
            if skipped or verdict in VERDICT_NOT_APPLICABLE:
                status.state = STATE_NOT_APPLICABLE
                status.source = SOURCE_MYQA
                status.reasons.append("latest reading not applicable")
            elif verdict == VERDICT_RED:
                status.state = STATE_RED
                status.source = SOURCE_MYQA
            elif verdict == VERDICT_AMBER:
                status.state = STATE_AMBER
                status.source = SOURCE_MYQA
            elif verdict is None:
                status.state = STATE_NO_DATA
            else:
                status.state = STATE_GREEN
                status.source = SOURCE_MYQA
        else:
            # statistical amber rule (dashboard.amber_rule, design D3):
            # the latest N consecutive sessions must each satisfy the rule
            flags = [daily_flag(pid) for (pid, _w, _t) in rows]
            head = flags[:daily_consecutive]
            if len(head) >= daily_consecutive and all(head):
                status.state = STATE_AMBER
                status.source = SOURCE_STATISTICAL
            else:
                status.state = STATE_GREEN
                status.source = SOURCE_STATISTICAL

        # --- warning-range duration (consecutive sessions, amber or red) ---
        def _in_range(tid, pid):
            if monthly_cadence:
                v = verdicts.get(tid)
                return v in (VERDICT_AMBER, VERDICT_RED)
            return daily_flag(pid)

        streak = 0
        walk_rows = rows or ([latest] if latest is not None else [])
        for pid, _w, tid in walk_rows[:_DURATION_LOOKBACK]:
            if monthly_cadence and tid is not None and tid in skipped_tis:
                break  # a not-applicable session interrupts the range
            if _in_range(tid, pid):
                streak += 1
            else:
                break
        status.duration_sessions = streak

        # --- trailing-90-day flag count -----------------------------------
        if monthly_cadence:
            status.flags_90d = sum(
                1
                for (_pid, _w, tid) in rows
                if tid is not None
                and tid not in skipped_tis
                and verdicts.get(tid) in (VERDICT_AMBER, VERDICT_RED)
            )
        else:
            status.flags_90d = sum(1 for (pid, _w, _t) in rows if _in_range(None, pid))

    return statuses


def clinical_status(series, now=None):
    """Convenience wrapper: the ClinicalStatus for one series."""
    return clinical_statuses([series], now=now)[series.pk]
