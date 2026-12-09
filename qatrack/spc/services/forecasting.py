"""SPC forecasting service — selection, crossings, red/amber (D5, 5.2–5.4).

The full contract per eligible series (design D5 + the ``spc-forecasting``
spec):

* **Selection** (5.2): rolling-origin backtest at 5/20 working days, RMSE +
  80 % interval score, ties to the simpler method; persisted per series and
  refreshed on segment change.
* **Crossings** (5.3): the SELECTED model is refit on the full current
  segment and re-simulated with the stored seed; per level P(≤7 d), P(≤30 d),
  median and 5th-percentile dates.
* **Alert states** (5.4): red when P(cross action ≤ 7 d) ≥ 0.5 or the last
  two clean points lie beyond the action level; amber when P(cross action ≤
  30 d) ≥ 0.5, P(cross early-warning ≤ 7 d) ≥ 0.5, or a directional
  EWMA/CUSUM signal is active toward the action level; otherwise ok.
* **Honest states**: insufficient data below the modelling floor (with the
  since-date), "no crossing forecast" when every P(≤30 d) < 5 % and the trend
  is not distinguishable from zero, and "not forecast" for ineligible series.

Levels come from the series' clinical action levels when a valid QATrack+
tolerance exists on the unit/test (the TG-142-derived myQA band; D3 of
spc-triage-recalibration), falling back to the series' ``forecast_levels``
config (fractions, default [0.01, 0.02, 0.03]: the first level early-warns,
the second acts). The provenance is recorded on the stored selection dict.
Refresh triggers (weekly schedule, nightly pass) are orchestrated by task 5.5.
"""

import logging

from django.utils import timezone

from qatrack.qa.models import UnitTestInfo
from qatrack.spc import models
from qatrack.spc.engine import forecast as fc_engine

logger = logging.getLogger("qatrack")

DEFAULT_FORECAST_LEVELS = [0.01, 0.02, 0.03]
RED_PROBABILITY = 0.5
AMBER_PROBABILITY = 0.5
NO_CROSSING_PROBABILITY = 0.05
#: consecutive points beyond the action level that force red
RED_CONSECUTIVE_BEYOND = 2


def _segment_values(segment):
    """The segment's clean, in-order values (Nones dropped)."""
    qs = (
        segment.points.filter(filtered=False)
        .order_by("work_completed", "id")
        .values_list("value_clean", flat=True)
    )
    return [v for v in qs if v is not None]


def _segment_key(segment):
    if segment is None:
        return None
    return {"segment_id": segment.pk, "valid_from": str(segment.valid_from)}


def _open_segment(series):
    return series.segments.filter(points__isnull=False).order_by("-valid_from").first()


def _get_row(series):
    return series.forecasts.order_by("-as_of").first()


def tolerance_forecast_levels(series):
    """(early_level, action_level) in reading units from the unit/test's
    tolerance — the TG-142-derived clinical action band (D3).

    QATrack+ tolerances are offsets from the UTI reference
    (``float_pass_fail`` compares ``diff = value - reference`` against the
    band), so raw levels are ``reference + band``; percent-type bands convert
    at the reference. Levels are |value| magnitudes, the convention the
    crossing machinery uses; the upper bounds are used when both sides
    exist. Returns None (caller falls back to sigma multiples) when the
    series has no test, no tolerance/reference, degenerate width, or a
    missing upper bound.
    """
    if series.test_id is None or series.unit_id is None:
        return None
    uti = (
        UnitTestInfo.objects.filter(unit_id=series.unit_id, test_id=series.test_id)
        .select_related("tolerance", "reference")
        .first()
    )
    if uti is None or uti.tolerance is None or uti.reference is None:
        return None
    tol = uti.tolerance
    ref = uti.reference.value
    if ref in (None, 0):
        return None
    if tol.act_high is None or tol.tol_high is None:
        return None
    present = [v for v in (tol.act_low, tol.tol_low, tol.act_high) if v is not None]
    if len(present) == 3 and tol.act_high <= tol.act_low:
        return None  # degenerate band

    def _raw(offset):
        if tol.type == "percent":
            return abs(ref * (1.0 + float(offset) / 100.0))
        return abs(ref + float(offset))

    early_level = _raw(tol.tol_high)
    action_level = _raw(tol.act_high)
    if action_level <= early_level:
        early_level, action_level = action_level, early_level
    return early_level, action_level


def _save_row(series, row, state, insufficient_since=None):
    row.state = state
    row.insufficient_since = insufficient_since
    row.as_of = timezone.now()
    row.save()
    return row


def _ensure_state_row(series, state, insufficient_since=None):
    row = _get_row(series)
    if row is None:
        row = models.SpcForecast(series=series)
    if (
        row.state == state
        and row.as_of is not None
        and not (
            state == models.SpcForecast.STATE_INSUFFICIENT
            and row.insufficient_since != insufficient_since
        )
    ):
        return row  # nothing changed
    return _save_row(series, row, state, insufficient_since)


def alert_state(
    levels_summary,
    action_level,
    early_level,
    recent_values,
    latest_signal=None,
    centre=None,
):
    """red / amber / ok per the spc-forecasting rules (task 5.4).

    ``recent_values``: the segment's last few clean values (for the
    two-consecutive-beyond-action red rule). ``latest_signal``: the series'
    newest SpcSignal (for the directional EWMA/CUSUM amber rule) — its
    rule_outcomes must carry ewma_breach/cusum_breach.
    """
    red = amber = False
    action_rec = levels_summary.get(float(action_level), {})
    early_rec = levels_summary.get(float(early_level), {})
    if action_rec.get("p_within_7d", 0.0) >= RED_PROBABILITY:
        red = True
    if len(recent_values) >= RED_CONSECUTIVE_BEYOND and all(
        abs(v) >= action_level for v in recent_values[-RED_CONSECUTIVE_BEYOND:]
    ):
        red = True
    if action_rec.get("p_within_30d", 0.0) >= AMBER_PROBABILITY:
        amber = True
    if early_rec.get("p_within_7d", 0.0) >= AMBER_PROBABILITY:
        amber = True
    if not red and not amber and latest_signal is not None and centre is not None:
        outcomes = latest_signal.rule_outcomes or {}
        directional = outcomes.get("ewma_breach") or outcomes.get("cusum_breach")
        if directional and recent_values:
            drift_dir = recent_values[-1] - centre
            # toward a crossing only when the excursion points away from
            # the centre in SOME direction (the levels are two-sided)
            amber = drift_dir != 0.0

    if red:
        return models.SpcForecast.STATE_RED
    if amber:
        return models.SpcForecast.STATE_AMBER
    return models.SpcForecast.STATE_OK


def refresh_series_forecast(series, force=False, seed=0, start_date=None):
    """Full forecast refresh for one series: select, refit, simulate, state.

    Cheap no-op when the persisted selection is already for the CURRENT
    segment and ``force`` is not set (the nightly pass calls this for every
    eligible series).
    """
    if not series.forecast_eligible:
        return _ensure_state_row(series, models.SpcForecast.STATE_NOT_FORECAST)

    segment = _open_segment(series)
    if segment is None:
        return _ensure_state_row(series, models.SpcForecast.STATE_INSUFFICIENT)
    values = _segment_values(segment)
    if len(values) < fc_engine.MIN_FIT_POINTS:
        return _ensure_state_row(
            series,
            models.SpcForecast.STATE_INSUFFICIENT,
            insufficient_since=segment.valid_from.date(),
        )
    key = _segment_key(segment)

    existing = _get_row(series)
    resolved = tolerance_forecast_levels(series)
    if resolved is not None:
        early_level, action_level = resolved
        levels = [early_level, action_level]
        provenance = "tolerance"
    else:
        levels = list(series.forecast_levels or DEFAULT_FORECAST_LEVELS)
        early_level, action_level = levels[0], (
            levels[1] if len(levels) > 1 else levels[0]
        )
        provenance = "sigma_fallback"
    reusable = (
        existing is not None
        and not force
        and existing.selection
        and existing.selection.get("segment") == key
        and existing.levels
        # a corrected tolerance changes the resolution — recompute it
        and existing.selection.get("levels") == levels
    )
    if reusable:
        return existing  # same era, already computed: zero work

    scores = fc_engine.backtest_candidates(values, seed=seed)
    winner = fc_engine.select_candidate(scores)
    candidate = fc_engine.refit_by_name(values, winner)

    if candidate is None:
        return _ensure_state_row(
            series,
            models.SpcForecast.STATE_INSUFFICIENT,
            insufficient_since=segment.valid_from.date(),
        )

    rng_seed = (
        existing.seed if existing is not None and existing.seed else seed
    ) or seed
    summary = fc_engine.simulate_crossings(
        candidate,
        levels,
        start_date=start_date or timezone.localdate(),
        seed=rng_seed,
    )
    no_crossing = all(
        rec["p_within_30d"] < NO_CROSSING_PROBABILITY for rec in summary.values()
    )

    latest_signal = series.signals.order_by("-work_completed").first()
    state = alert_state(
        summary,
        action_level,
        early_level,
        recent_values=values,
        latest_signal=latest_signal,
        centre=segment.centre,
    )

    row = existing if existing is not None else models.SpcForecast(series=series)
    row.selection = {
        "method": winner,
        "segment": key,
        "n_points": len(values),
        "horizons": list(fc_engine.BACKTEST_HORIZONS),
        "alpha": fc_engine.BACKTEST_ALPHA,
        "levels": levels,
        "action_level": action_level,
        "early_level": early_level,
        "levels_provenance": provenance,
        "no_crossing_forecast": no_crossing,
    }
    row.backtest = scores
    row.levels = {
        str(level): {
            "p_within_7d": rec["p_within_7d"],
            "p_within_30d": rec["p_within_30d"],
            "median_date": (
                rec["median_date"].isoformat() if rec["median_date"] else None
            ),
            "p05_date": rec["p05_date"].isoformat() if rec["p05_date"] else None,
        }
        for level, rec in summary.items()
    }
    row.seed = rng_seed
    return _save_row(series, row, state)


def refresh_series_forecasts(queryset=None, force=False, seed=0):
    """Bulk refresh over eligible series (the 5.5 nightly building block)."""
    qs = (
        queryset
        if queryset is not None
        else models.SpcSeries.objects.filter(enabled=True, forecast_eligible=True)
    )
    done = 0
    for series in qs.iterator():
        try:
            refresh_series_forecast(series, force=force, seed=seed)
        except Exception as exc:  # noqa: BLE001 — one bad series must not stop the pass
            logger.exception("Forecast refresh failed for %s: %s", series.slug, exc)
            continue
        done += 1
    return {"refreshed": done}


def reset_after_event(series):
    """Event reset (task 5.4 / spec 'Forecast reset on events'): the new era
    invalidates the persisted selection, so the next refresh recomputes from
    post-boundary data only — and until the new segment has enough points the
    state is 'insufficient since <boundary>' with no extrapolation."""
    row = _get_row(series)
    if row is None:
        row = models.SpcForecast(series=series)
    if row.selection:
        row.selection = None
        row.levels = None
    segment = _open_segment(series)
    since = segment.valid_from.date() if segment is not None else timezone.localdate()
    if segment is None or len(_segment_values(segment)) < fc_engine.MIN_FIT_POINTS:
        return _save_row(series, row, models.SpcForecast.STATE_INSUFFICIENT, since)
    return refresh_series_forecast(series, force=True)
