"""SPC detection engine — Phase II monitoring (change spc-engine, D3 / task 3.5).

Per-point Phase II evaluation against a segment baseline (centre, σ):

* **I-chart breach** ("action"): |x − centre| > 3.0·σ — the three-sigma limits
  on the segment sigma (settle-window standard deviation; task 3.17 revised
  the estimator, see baselines.py).
* **EWMA** λ = 0.2, L = 2.86 (Sanghangthum's daily-QA choice): z₀ = centre,
  z_t = λ·x_t + (1−λ)·z_{t−1}, textbook time-varying limits
  centre ± L·σ·√(λ(1−(1−λ)^{2t})/(2−λ)) — catches sustained small shifts the
  Shewhart chart misses.
* **Two-sided CUSUM** in σ units, k = 0.5 (allowance), h = 5 (decision
  interval): standardised increments; a breach signals at S ≥ h and the
  affected side resets. Catches small persistent drifts.
* **Nelson rules 1–4** on the standardised residual: 1 — point beyond 3σ;
  2 — 9 consecutive same side; 3 — 6 consecutive increasing/decreasing;
  4 — 14 consecutive alternating. Rule numbers stored per point.

All functions are pure: arrays in, per-point dicts out. Incremental runs
(task 3.7) evaluate the tail of the series with carried EWMA/CUSUM state;
full recomputes evaluate whole segments — both call the same functions.
"""

import numpy as np

EWMA_LAMBDA = 0.2
EWMA_L = 2.86
CUSUM_K = 0.5  # allowance, in sigma units
CUSUM_H = 5.0  # decision interval, in sigma units

I_LIMIT_FACTOR = 3.0  # re-exported convenience (3σ I-chart half-width)

# Nelson rule numbering (standard)
NELSON_RULE_DESCRIPTIONS = {
    1: "point beyond 3 sigma",
    2: "9 consecutive points same side of centre",
    3: "6 consecutive points all increasing or all decreasing",
    4: "14 consecutive points alternating up and down",
}


def ewma_limits(centre, sigma, t):
    """Textbook time-varying EWMA limit half-width at step t (1-based)."""
    lam = EWMA_LAMBDA
    factor = np.sqrt(lam * (1.0 - (1.0 - lam) ** (2 * t)) / (2.0 - lam))
    return EWMA_L * sigma * factor


def nelson_rules(z_values):
    """Nelson rules 1–4 for a sequence of standardised residuals.

    Returns a list (parallel to ``z_values``) of the rule numbers violated at
    each point; the first point of each run carries the flag.
    """
    z = list(z_values)
    flags = [[] for _ in z]

    for t, value in enumerate(z):
        if abs(value) > 3.0:
            flags[t].append(1)

    # Rule 2: nine consecutive on one side (flag at the run's 9th point)
    run_side = 0  # +1 / -1 streak length, 0 = none
    for t, value in enumerate(z):
        if value > 0:
            run_side = run_side + 1 if run_side > 0 else 1
        elif value < 0:
            run_side = run_side - 1 if run_side < 0 else -1
        else:
            run_side = 0
            continue
        if abs(run_side) == 9:
            flags[t].append(2)

    # Rule 3: six consecutive points steadily increasing or decreasing
    # (5 transitions; Nelson fires at the 6th point)
    run_up = run_down = 0
    for t in range(1, len(z)):
        if z[t] > z[t - 1]:
            run_up = run_up + 1 if run_up else 1
            run_down = 0
        elif z[t] < z[t - 1]:
            run_down = run_down + 1 if run_down else 1
            run_up = 0
        else:
            run_up = run_down = 0
        if run_up == 5 or run_down == 5:
            flags[t].append(3)

    # Rule 4: fourteen consecutive points alternating up and down
    # (13 direction reversals; flagged at the 14th point)
    alt = 0
    prev_dir = 0
    for t in range(1, len(z)):
        if z[t] > z[t - 1]:
            direction = 1
        elif z[t] < z[t - 1]:
            direction = -1
        else:
            direction = 0
        if direction == 0:
            alt, prev_dir = 0, 0
        elif prev_dir == 0 or direction == prev_dir:
            alt, prev_dir = 1, direction
        else:
            alt += 1
            prev_dir = direction
        if alt == 13:
            flags[t].append(4)

    return flags


def monitor_segment(values, centre, sigma, ewma_state=None, cusum_state=None):
    """Evaluate Phase II verdicts for one segment of clean values.

    ``ewma_state``/``cusum_state``: carried ``(z, s_plus, s_minus)`` tuples
    from a previous incremental batch (None = segment start). Returns a list
    of per-point dicts with the EWMA/CUSUM state after each point and the
    violated rule numbers.
    """
    values = np.asarray(values, dtype=float)
    if ewma_state is None:
        ewma_prev = centre
    else:
        ewma_prev = float(ewma_state[0])
    if cusum_state is None:
        s_plus_prev = s_minus_prev = 0.0
    else:
        s_plus_prev, s_minus_prev = float(cusum_state[0]), float(cusum_state[1])

    results = []
    for t, raw in enumerate(values, start=1):
        if np.isnan(raw):
            results.append(
                {
                    "value": None,
                    "beyond_limits": False,
                    "ewma": ewma_prev,
                    "ewma_breach": False,
                    "cusum_plus": s_plus_prev,
                    "cusum_minus": s_minus_prev,
                    "cusum_breach": False,
                    "nelson": [],
                }
            )
            continue

        z = (
            (raw - centre) / sigma
            if sigma > 0
            else (0.0 if raw == centre else np.inf * np.sign(raw - centre))
        )
        beyond = (
            abs(raw - centre) > I_LIMIT_FACTOR * sigma if sigma > 0 else raw != centre
        )

        ewma = EWMA_LAMBDA * raw + (1.0 - EWMA_LAMBDA) * ewma_prev
        ewma_limit = ewma_limits(centre, sigma, t) if sigma > 0 else 0.0
        ewma_breach = abs(ewma - centre) > ewma_limit if sigma > 0 else ewma != centre

        s_plus = max(0.0, s_plus_prev + z - CUSUM_K)
        s_minus = max(0.0, s_minus_prev + (-z) - CUSUM_K)
        cusum_breach = s_plus >= CUSUM_H or s_minus >= CUSUM_H
        if cusum_breach:
            # reset the breached side; the other side carries forward — the
            # persisted values ARE the carried state (incremental contract)
            carried_plus = 0.0 if s_plus >= CUSUM_H else s_plus
            carried_minus = 0.0 if s_minus >= CUSUM_H else s_minus
        else:
            carried_plus, carried_minus = s_plus, s_minus

        results.append(
            {
                "value": float(raw),
                "beyond_limits": bool(beyond),
                "ewma": float(ewma),
                "ewma_breach": bool(ewma_breach),
                "cusum_plus": float(carried_plus),
                "cusum_minus": float(carried_minus),
                "cusum_breach": bool(cusum_breach),
                "nelson": [],  # filled below (needs the whole run)
                "_z": float(z),
            }
        )
        ewma_prev = ewma
        s_plus_prev, s_minus_prev = carried_plus, carried_minus

    zs = [r["_z"] for r in results if r["value"] is not None]
    rule_flags = nelson_rules(zs)
    idx = 0
    for r in results:
        if r["value"] is None:
            continue
        r["nelson"] = rule_flags[idx]
        idx += 1
    for r in results:
        r.pop("_z", None)
    return results
