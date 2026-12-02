"""SPC forecasting engine — candidate fitters (change spc-engine, D5 / task 5.1).

Each forecastable series' CURRENT segment is modelled by a small ensemble:

* **ARIMA(p, d, q)** with p, q ≤ 2 and d ∈ {0, 1}. Within each d the (p, q)
  grid is chosen by AIC; the d=1 family carries drift (linear trend in
  levels — the Zwan-benchmark form). The d=0 candidate keeps intervals honest
  on stationary segments (a d=1-only ensemble assigns a zero-drift series
  sitting 10σ from the 1 % level P(cross ≤ 30 d) ≈ 7 %).
* **Holt damped ETS** (additive trend, damping estimated) — damped trends
  extrapolate short segments without running away.
* **Theil–Sen segment slope** — robust to outliers, exact on linear drift.

All candidates expose the same interface: ``forecast(steps)`` (mean path),
``interval(steps, alpha)`` (equal-tailed bounds from simulated paths), and
``simulate(steps, n_paths, rng)`` (seeded Monte-Carlo paths in WORKING-DAY
steps; date mapping is the caller's concern). Fit failures degrade to
candidate exclusion, never an exception — the weekly job must not die on one
bad segment.

Selection (backtest scoring, persistence, refresh triggers) is task 5.2;
crossing distributions and alert states are tasks 5.3/5.4.
"""

import datetime
import warnings
import zlib

import numpy as np
from scipy.stats import theilslopes

WORKING_DAYS_PER_YEAR = 261
DEFAULT_STEPS = 90

#: rough complexity rank for tie-breaking selection (lower = simpler)
COMPLEXITY = {
    "theil_sen": 1,
    "holt_damped": 3,
    "arima_d0": 2,
    "arima_d1": 4,
}

MIN_FIT_POINTS = 20  # below this a segment is not modelled (insufficient)


class Candidate:
    """A fitted forecast model: mean forecast, intervals, seeded paths."""

    def __init__(self, name, complexity, forecast_fn, simulate_fn, n_points):
        self.name = name
        self.complexity = complexity
        self._forecast_fn = forecast_fn
        self._simulate_fn = simulate_fn
        self.n_points = n_points

    def forecast(self, steps=DEFAULT_STEPS):
        return np.asarray(self._forecast_fn(steps), dtype=float)

    def interval(self, steps=DEFAULT_STEPS, alpha=0.2, n_paths=400, rng=None):
        """Equal-tailed (alpha/2, 1-alpha/2) bounds via simulated paths."""
        paths = self.simulate(steps, n_paths=n_paths, rng=rng)
        lo = np.quantile(paths, alpha / 2.0, axis=0)
        hi = np.quantile(paths, 1.0 - alpha / 2.0, axis=0)
        return lo, hi

    def simulate(self, steps=DEFAULT_STEPS, n_paths=10000, rng=None):
        rng = rng if rng is not None else np.random.default_rng()
        return np.asarray(self._simulate_fn(steps, n_paths, rng), dtype=float)


def _fit_arima(values, p, q, d):
    from statsmodels.tsa.arima.model import ARIMA

    order = (p, d, q)
    trend = "t" if d == 1 else "c"  # drift on differenced models
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        # synthetic daily index: silences frequency warnings and enables
        # anchored simulation
        index = np.arange(len(values))
        model = ARIMA(
            np.asarray(values, dtype=float),
            order=order,
            trend=trend,
            # statsmodels needs a supported index; a plain RangeIndex works
            # for simulation when no date info is required
        )
        res = model.fit()
        name = f"arima_d{d}_p{p}_q{q}"

        def forecast(steps):
            return np.asarray(res.get_forecast(steps).predicted_mean)

        def simulate(steps, n_paths, rng):
            sim = res.simulate(
                nsimulations=steps,
                anchor="end",
                repetitions=n_paths,
                random_state=rng,
            )
            arr = np.asarray(sim, dtype=float)
            if arr.ndim == 3:  # (steps, 1, reps)
                arr = arr[:, 0, :]
            if arr.shape == (steps, n_paths):  # statsmodels orientation
                arr = arr.T
            return arr

    return Candidate(
        name, COMPLEXITY[f"arima_d{d}"] + p + q, forecast, simulate, len(values)
    ), float(res.aic)


def _fit_holt_damped(values):
    from statsmodels.tsa.holtwinters import ExponentialSmoothing

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        res = ExponentialSmoothing(
            np.asarray(values, dtype=float), trend="add", damped_trend=True
        ).fit()
        sigma = float(np.std(res.resid, ddof=1)) if len(res.resid) > 2 else 0.0
        level = float(res.level[-1])
        # current trend estimate and damping factor (statsmodels keeps the
        # trend SERIES in res.trend, not in params)
        b = float(res.trend[-1]) if res.trend is not None else 0.0
        phi = float(res.params.get("damping_trend", 1.0) or 1.0)

        def forecast(steps):
            t = np.arange(1, steps + 1)
            phi_t = np.array([sum(phi**k for k in range(1, int(i) + 1)) for i in t])
            return level + b * phi_t

        def simulate(steps, n_paths, rng):
            t = np.arange(1, steps + 1)
            phi_t = np.array([sum(phi**k for k in range(1, int(i) + 1)) for i in t])
            base = level + np.outer(np.ones(n_paths), b * phi_t)
            errors = rng.normal(0.0, sigma, size=(n_paths, steps))
            return base + errors

    return Candidate(
        "holt_damped", COMPLEXITY["holt_damped"], forecast, simulate, len(values)
    )


def _fit_theil_sen(values):
    x = np.arange(len(values), dtype=float)
    slope, intercept, _lo, _hi = theilslopes(values, x)
    resid = np.asarray(values, dtype=float) - (intercept + slope * x)
    sigma = float(np.std(resid, ddof=1)) if len(resid) > 2 else 0.0

    def forecast(steps):
        t = np.arange(len(values), len(values) + steps, dtype=float)
        return intercept + slope * t

    def simulate(steps, n_paths, rng):
        t = np.arange(len(values), len(values) + steps, dtype=float)
        base = np.outer(np.ones(n_paths), intercept + slope * t)
        # residual bootstrap: empirical, robust, seeded via rng
        idx = rng.integers(0, resid.size, size=(n_paths, steps))
        return base + resid[idx]

    return Candidate(
        "theil_sen", COMPLEXITY["theil_sen"], forecast, simulate, len(values)
    )


def fit_arima_family(values, d, p_max=2, q_max=2):
    """Best ARIMA(p, d, q) on the (p, q) grid by AIC (drift when d = 1)."""
    best, best_aic = None, np.inf
    for p in range(p_max + 1):
        for q in range(q_max + 1):
            try:
                cand, aic = _fit_arima(values, p, q, d)
            except Exception:  # noqa: BLE001 — a bad cell loses, the grid lives
                continue
            if aic < best_aic:
                best, best_aic = cand, aic
    return best


def fit_candidates(values):
    """Fit the whole candidate ensemble on one segment's clean values.

    Returns a list of :class:`Candidate` (possibly fewer than the full set —
    failed fits and too-short segments drop out). An empty list means
    "insufficient data to forecast".
    """
    values = np.asarray([v for v in values if not np.isnan(v)], dtype=float)
    if values.size < MIN_FIT_POINTS:
        return []

    candidates = []
    for d in (0, 1):
        cand = fit_arima_family(values, d)
        if cand is not None:
            candidates.append(cand)
    for fitter in (_fit_holt_damped, _fit_theil_sen):
        try:
            candidates.append(fitter(values))
        except Exception:  # noqa: BLE001 — one bad fitter loses, the rest live
            continue
    return candidates


# ---------------------------------------------------------------------------
# Rolling-origin backtest + selection (design D5 / task 5.2)
# ---------------------------------------------------------------------------

BACKTEST_HORIZONS = (5, 20)  # working days
BACKTEST_ALPHA = 0.2  # 80 % interval score
BACKTEST_MAX_ORIGINS = 4


def winkler_score(actual, lo, hi, alpha=BACKTEST_ALPHA):
    """Interval (Winkler) score: width plus 2/alpha penalties per breach."""
    actual = np.asarray(actual, dtype=float)
    lo = np.asarray(lo, dtype=float)
    hi = np.asarray(hi, dtype=float)
    width = hi - lo
    pen = np.where(actual < lo, lo - actual, 0.0) + np.where(
        actual > hi, actual - hi, 0.0
    )
    return width + (2.0 / alpha) * pen


def _origins(n, horizon, max_origins=BACKTEST_MAX_ORIGINS):
    """Rolling-origin start points: end-anchored, spaced by the horizon,
    each leaving at least MIN_FIT_POINTS training points."""
    origins = []
    t0 = n - horizon
    while t0 >= MIN_FIT_POINTS and len(origins) < max_origins:
        origins.append(t0)
        t0 -= horizon
    return origins


def backtest_candidates(
    values,
    horizons=BACKTEST_HORIZONS,
    alpha=BACKTEST_ALPHA,
    max_origins=BACKTEST_MAX_ORIGINS,
    n_paths=200,
    seed=0,
):
    """Score the candidate ensemble by rolling-origin backtest.

    For each horizon and each end-anchored origin the ensemble is refitted on
    the prefix and scored on the held-out block: RMSE plus the 80 % interval
    (Winkler) score. Returns ``{name: {score, rmse, winkler, per_horizon,
    complexity, n_points}}`` — ``score`` is the selection criterion (lower
    better); candidates absent from a fit are simply absent from the result.
    """
    values = np.asarray([v for v in values if not np.isnan(v)], dtype=float)
    n = values.size
    records = {}

    for h in horizons:
        for t0 in _origins(n, h, max_origins):
            train, actual = values[:t0], values[t0 : t0 + h]
            for cand in fit_candidates(train):
                rec = records.setdefault(
                    cand.name,
                    {
                        "score": 0.0,
                        "rmse": 0.0,
                        "winkler": 0.0,
                        "per_horizon": {},
                        "complexity": cand.complexity,
                        "n_points": t0,
                        "blocks": 0,
                    },
                )
                rng = np.random.default_rng(
                    [seed, zlib.crc32(cand.name.encode()), t0, h]
                )
                f = cand.forecast(h)
                lo, hi = cand.interval(h, alpha=alpha, n_paths=n_paths, rng=rng)
                err = f - actual
                rmse = float(np.sqrt(np.mean(err**2)))
                wink = float(np.mean(winkler_score(actual, lo, hi, alpha)))
                rec["rmse"] += rmse
                rec["winkler"] += wink
                rec["score"] += rmse + wink
                rec["blocks"] += 1
                rec["per_horizon"].setdefault(
                    str(h), {"rmse": 0.0, "winkler": 0.0, "blocks": 0}
                )
                ph = rec["per_horizon"][str(h)]
                ph["rmse"] += rmse
                ph["winkler"] += wink
                ph["blocks"] += 1

    # normalise per block count so horizons with more origins don't dominate
    for rec in records.values():
        blocks = max(1, rec.pop("blocks"))
        rec["score"] /= blocks
        rec["rmse"] /= blocks
        rec["winkler"] /= blocks
        for ph in rec["per_horizon"].values():
            ph_blocks = max(1, ph.pop("blocks"))
            ph["rmse"] /= ph_blocks
            ph["winkler"] /= ph_blocks
        rec["per_horizon"] = {
            k: {"rmse": v["rmse"], "winkler": v["winkler"]}
            for k, v in sorted(rec["per_horizon"].items())
        }
    return records


def select_candidate(scores):
    """Lowest backtest score; ties within tolerance go to the SIMPLER method
    (design D5). Returns the winning name or None."""
    if not scores:
        return None
    best_score = min(rec["score"] for rec in scores.values())
    tol = 1e-9 * max(1.0, abs(best_score))
    tied = [
        (rec["complexity"], name)
        for name, rec in scores.items()
        if rec["score"] <= best_score + tol
    ]
    return min(tied)[1]


# ---------------------------------------------------------------------------
# Monte-Carlo crossing times (design D5 / task 5.3)
# ---------------------------------------------------------------------------

DEFAULT_MC_PATHS = 10000
MC_HORIZON_STEPS = 90  # working days


def working_day_dates(start_date, steps, holidays=None):
    """The ``steps`` working days following ``start_date`` (exclusive of it).

    ``holidays`` is an optional set of excluded dates (pluggable calendar —
    design D5; default: weekends only, AU NSW feed deferred to an open
    question).
    """
    holidays = holidays or frozenset()
    dates = []
    day = start_date
    while len(dates) < steps:
        day += datetime.timedelta(days=1)
        if day.weekday() < 5 and day not in holidays:
            dates.append(day)
    return dates


def first_crossing_steps(paths, level):
    """Per path, the 0-based step where |value| first reaches ``level``.

    Returns a float array (``np.inf`` where the path never crosses).
    """
    exceeded = np.abs(paths) >= level
    if not exceeded.any():
        return np.full(paths.shape[0], np.inf)
    steps = np.argmax(exceeded, axis=1).astype(float)
    steps[~exceeded.any(axis=1)] = np.inf
    return steps


def crossing_summary(paths, levels, start_date=None, holidays=None):
    """Per-level crossing statistics over simulated paths.

    ``paths``: (n_paths, steps) simulated values. ``levels``: absolute
    thresholds (|value| crossing counts — output/constancy series wander
    either way). Returns ``{level: {"p_within_7d", "p_within_30d",
    "median_step", "median_date", "p05_step", "p05_date"}}`` where a date of
    None means "not reached within the horizon (5th percentile)".
    """
    start_date = start_date or datetime.date.today()
    out = {}
    for level in levels:
        steps = first_crossing_steps(paths, level)
        finite = steps[np.isfinite(steps)]
        rec = {
            "p_within_7d": float(np.mean(steps < 7)),
            "p_within_30d": float(np.mean(steps < 30)),
        }
        if finite.size:
            med = float(np.median(finite))
            p05 = float(np.percentile(finite, 5))
            rec["median_step"] = med
            rec["p05_step"] = p05
            # dates need ceil: a crossing on step k is ON the (k+1)-th day
            med_dates = working_day_dates(start_date, int(min(med, 90)) + 1, holidays)
            rec["median_date"] = med_dates[-1] if med_dates else None
            p05_dates = working_day_dates(start_date, int(min(p05, 90)) + 1, holidays)
            rec["p05_date"] = p05_dates[-1] if p05_dates else None
        else:
            rec.update(
                median_step=None,
                p05_step=None,
                median_date=None,
                p05_date=None,
            )
        out[float(level)] = rec
    return out


def simulate_crossings(
    candidate,
    levels,
    start_date=None,
    n_paths=DEFAULT_MC_PATHS,
    steps=MC_HORIZON_STEPS,
    seed=None,
    holidays=None,
):
    """Fit-independent convenience: seeded paths -> crossing summary."""
    rng = np.random.default_rng(seed)
    paths = candidate.simulate(steps=steps, n_paths=n_paths, rng=rng)
    return crossing_summary(paths, levels, start_date=start_date, holidays=holidays)


def refit_by_name(values, name):
    """Refit ONE candidate by its selection name (the nightly contract: refit
    the selected model on the full segment, then re-simulate)."""
    values = np.asarray([v for v in values if not np.isnan(v)], dtype=float)
    if name is None:
        return None
    if name.startswith("arima_d"):
        parts = name.split("_")
        d, p, q = int(parts[1][1:]), int(parts[2][1:]), int(parts[3][1:])
        try:
            cand, _aic = _fit_arima(values, p, q, d)
        except Exception:  # noqa: BLE001 — degrade like the original fit
            return None
        return cand
    try:
        fitter = _fit_holt_damped if name == "holt_damped" else _fit_theil_sen
        return fitter(values)
    except Exception:  # noqa: BLE001
        return None
