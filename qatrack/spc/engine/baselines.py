"""SPC detection engine — Phase I baselines (change spc-engine, D3 / task 3.3).

Individuals (I-MR) baseline per segment:

* centre  = median of the segment's clean points
* sigma   = MR̄ / d2(2) with d2(2) = 1.128. MR̄ is estimated with Nelson's
  iteration for the MR chart: moving ranges above the MR-chart UCL
  (D4·MR̄ = 3.267·MR̄) are excluded and MR̄ re-estimated, to convergence
  (bounded at 5 passes). Estimating on "Nelson-clean" consecutive pairs keeps
  gross contaminants (stray 99999s the physical-range filter missed, one-off
  spikes) from inflating sigma — and MR-based exclusion, unlike 3σ point
  exclusion, stays unbiased on long in-control runs.
* I-chart limits = centre ± 2.66·σ (3/d2(2)); MR-chart UCL = 3.267·MR̄ (D4, n=2).
* Full limits are trusted only from the tier floor of clean points
  (daily 10 / weekly 6 / monthly 5 / quarterly 4); below the floor the segment
  reports ``sufficient=False`` (the provisional-baseline path, task 3.4,
  handles monitoring across that gap when a predecessor segment exists).
"""

import numpy as np

D2_TWO_POINT = 1.128  # ASTM d2 for n = 2 (unbiased MR -> sigma)
I_LIMIT_FACTOR = 2.66  # 3 / 1.128 — I-chart limit half-width
MR_UCL_FACTOR = 3.267  # D4 for n = 2 — MR chart upper control limit

TIER_FLOORS = {
    "daily": 10,
    "weekly": 6,
    "monthly": 5,
    "quarterly": 4,
}

# Settle-then-freeze (design D10, task 3.10): the baseline is DEFINED as the
# Phase I estimate over the segment's first `settle_count_for_tier` clean
# points; past the window the baseline is frozen and appended points cannot
# change it — which makes append-path, full-path and backfill agree by
# construction. Configurable via scope.yaml `defaults.settle_points`.
TIER_SETTLE = {
    "daily": 60,
    "weekly": 20,
    "monthly": 12,
    "quarterly": 6,
}

DEFAULT_FLOOR = 10
DEFAULT_SETTLE = 60
_MAX_NELSON_ITERATIONS = 5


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

    Returns a dict: ``centre``, ``sigma_mr``, ``mr_bar``, ``n_points`` (clean
    points), ``sufficient`` (n_points >= tier floor), ``settled`` (n_points >=
    settle when a settle window is given), ``ucl``/``lcl`` (or None when sigma
    is degenerate), ``excluded`` (point indices touched by pairs dropped in
    the Nelson iteration).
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

    mr_all = moving_ranges(clean_est)
    pair_kept = np.ones(mr_all.shape, dtype=bool)
    mr_bar = float(np.mean(mr_all))
    for _ in range(_MAX_NELSON_ITERATIONS):
        mr_bar = float(np.mean(mr_all[pair_kept])) if pair_kept.any() else 0.0
        new_kept = mr_all <= MR_UCL_FACTOR * mr_bar
        if (new_kept == pair_kept).all():
            break
        pair_kept = new_kept

    if pair_kept.any():
        mr_bar = float(np.mean(mr_all[pair_kept]))
        sigma = mr_bar / D2_TWO_POINT
    else:
        mr_bar, sigma = None, None

    excluded = sorted(
        {int(i) + int(offset) for i in np.flatnonzero(~pair_kept) for offset in (0, 1)}
    )
    ucl = lcl = None
    if sigma is not None:
        ucl = centre + I_LIMIT_FACTOR * sigma
        lcl = centre - I_LIMIT_FACTOR * sigma
    return {
        "centre": centre,
        "sigma_mr": sigma,
        "mr_bar": mr_bar,
        "n_points": n_points,
        "sufficient": sufficient,
        "settled": settled,
        "ucl": ucl,
        "lcl": lcl,
        "excluded": excluded,
    }
