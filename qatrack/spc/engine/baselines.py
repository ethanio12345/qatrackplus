"""SPC engine — Phase I baselines (change spc-engine, D3 / tasks 3.3 + 3.17).

Individuals-chart baseline per segment:

* centre  = median of the segment's clean points
* sigma   = **standard deviation of the segment's first ``settle`` clean
  points** (ddof=1). Limits are centre ± 3.0·sigma — plain three-sigma on a
  directly estimated spread.

**Why not the published I-MR (MR̄/d2) estimator (revised by task 3.17,
2026-12-03):** the I-MR constants (d2 1.128, limits 3/d2 = 2.66) assume
iid points. Production MPC daily data is strongly autocorrelated within an
era (lag-1 r ≈ 0.5–0.6 on beam/collimation metrics), so the real within-era
spread is 1.5–1.9× the short-term MR sigma — monitoring against MR-based
limits flooded the chart with false actions (26 % of points "action",
against a ~0.3 % normal-theory rate), measured across 400 settled segments.
The settle-window standard deviation absorbs the autocorrelation into the
scale estimate: the beyond-limits rate falls to 2–4 % on the same families
while ~35 % of genuinely gross points (beyond 4σ_MR) stay flagged. Detection
of sustained shifts remains EWMA/CUSUM's job (parameterised in sigma units,
so they rescale consistently). The MR estimator is retained only for
diagnostics (``moving_ranges``); the ``sigma_mr`` key/field name is kept for
compatibility and stores the std-basis sigma.
* Full limits are trusted only from the tier floor of clean points
  (daily 10 / weekly 6 / monthly 5 / quarterly 4); below the floor the segment
  reports ``sufficient=False`` (the provisional-baseline path, task 3.4,
  handles monitoring across that gap when a predecessor segment exists).
"""

import numpy as np

D2_TWO_POINT = 1.128  # ASTM d2 for n = 2 — MR diagnostics only (see above)
I_LIMIT_FACTOR = 3.0  # three-sigma I-chart half-width (sigma estimated directly)

TIER_FLOORS = {
    "daily": 10,
    "weekly": 6,
    "monthly": 5,
    "quarterly": 4,
}

# Settle-then-freeze (design D10, task 3.10): the baseline is DEFINED as the
# estimate over the segment's first `settle_count_for_tier` clean points;
# past the window the baseline is frozen and appended points cannot change it
# — which makes append-path, full-path and backfill agree by construction.
# Configurable via scope.yaml `defaults.settle_points`.
TIER_SETTLE = {
    "daily": 60,
    "weekly": 20,
    "monthly": 12,
    "quarterly": 6,
}

DEFAULT_FLOOR = 10
DEFAULT_SETTLE = 60


def floor_for_tier(tier):
    """Tier-aware minimum number of clean points for full Phase I limits."""
    return TIER_FLOORS.get(tier, DEFAULT_FLOOR)


def settle_count_for_tier(tier, cfg=None):
    """Settling-window length for ``tier``.

    ``cfg`` is the merged scope ``settle_points`` mapping (see
    ``qatrack.spc.scope.settle_points``); a config override wins over the
    module default.
    """
    if cfg:
        value = cfg.get(tier, cfg.get(str(tier)))
        if value is not None:
            return int(value)
    return TIER_SETTLE.get(tier, DEFAULT_SETTLE)


def moving_ranges(values):
    """|successive differences| — empty when fewer than 2 points."""
    values = np.asarray(values, dtype=float)
    if values.size < 2:
        return np.array([])
    return np.abs(np.diff(values))


def phase_i_baseline(values, tier="daily", settle=None):
    """Compute the I-MR baseline for one segment of clean values.

    With ``settle`` given (settle-then-freeze, design D10), the centre and
    sigma are estimated over the segment's FIRST ``settle`` clean points only;
    beyond the window the baseline is frozen (``settled=True``) and appended
    points cannot change it. ``n_points`` still counts ALL clean points (it
    feeds sufficiency and the segment's stored n).

    Returns a dict: ``centre``, ``sigma_mr`` (the settle-window standard
    deviation — key name historical, see module docstring), ``mr_bar`` (None,
    legacy), ``n_points`` (clean
    points), ``sufficient`` (n_points >= tier floor), ``settled`` (n_points >=
    settle when a settle window is given), ``ucl``/``lcl`` (or None when sigma
    is degenerate), ``excluded`` (always empty, legacy).
    ``sigma_mr`` is None for fewer than 2 points; 0.0 for a constant series
    (the monitor treats any deviation from a zero-sigma baseline as a breach).
    """
    values = np.asarray(values, dtype=float)
    clean = np.asarray([v for v in values if not np.isnan(v)], dtype=float)
    n_points = int(clean.size)
    floor = floor_for_tier(tier)
    sufficient = n_points >= floor
    settled = bool(settle is not None and n_points >= settle)

    # freeze: estimate only over the settling window (design D10)
    clean_est = clean[:settle] if settle is not None else clean

    centre = float(np.median(clean_est)) if n_points else None
    if n_points < 2:
        return {
            "centre": centre,
            "sigma_mr": None,
            "mr_bar": None,
            "n_points": n_points,
            "sufficient": False,
            "settled": False,
            "ucl": None,
            "lcl": None,
            "excluded": [],
        }

    sigma = float(np.std(clean_est, ddof=1))

    ucl = centre + I_LIMIT_FACTOR * sigma
    lcl = centre - I_LIMIT_FACTOR * sigma
    return {
        "centre": centre,
        "sigma_mr": sigma,
        "mr_bar": None,
        "n_points": n_points,
        "sufficient": sufficient,
        "settled": settled,
        "ucl": ucl,
        "lcl": lcl,
        "excluded": [],
    }
