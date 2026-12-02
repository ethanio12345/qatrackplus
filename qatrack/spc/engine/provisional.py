"""SPC detection engine — provisional baseline (change spc-engine, D3 / task 3.4).

After every segment boundary (calibration, re-baseline, detected change) the
agreed "carry σ_MR" behaviour applies: monitoring resumes on the FIRST
post-boundary point against

* centre = last Nelson-clean pre-boundary value, and
* sigma   = the previous segment's σ_MR (inherited),

marked ``provisional``. The centre is re-estimated from the segment's own
data after the tier re-estimation count of clean points (daily 5 / weekly 3 /
monthly 3 / quarterly 2), and full Phase I re-baselining happens at the tier
floor (task 3.3). Without this, every calibration would blind monitoring for
5 days (daily lists) up to ~15 months (quarterly chamber series).

Segments below the tier floor *without* a predecessor report "insufficient"
(no monitoring) — that path lives in the recompute driver (task 3.7).
"""

import numpy as np

from qatrack.spc.engine.baselines import phase_i_baseline

# clean points after which the provisional centre is replaced by the
# segment's own estimate
TIER_REESTIMATE = {
    "daily": 5,
    "weekly": 3,
    "monthly": 3,
    "quarterly": 2,
}

DEFAULT_REESTIMATE = 5


def reestimate_count(tier):
    """Clean points needed before the provisional centre is replaced."""
    return TIER_REESTIMATE.get(tier, DEFAULT_REESTIMATE)


def baseline_after_boundary(
    segment_values,
    tier="daily",
    previous_centre=None,
    previous_sigma=None,
    settle=None,
):
    """Baseline state for the points after a segment boundary.

    Parameters
    ----------
    segment_values : array-like
        Clean (NaN-filtered) values of the NEW segment, oldest first.
    previous_centre, previous_sigma
        The predecessor segment's last clean centre value and σ_MR. When
        either is None there is no predecessor: the segment must stand on its
        own (full Phase I once the tier floor is met, "insufficient" before).
    settle : int, optional
        Settle-then-freeze window (design D10): Phase I estimates use the
        first ``settle`` clean points; ``settled`` marks a window-frozen
        baseline.

    Returns a dict:
      * ``mode``: "provisional" (inherited σ, carried centre), "reestimated"
        (enough clean points to replace the centre; σ still inherited),
        "full" (Phase I on own data), or "insufficient".
      * ``centre``, ``sigma_mr``, ``n_points``, ``settled``.
    """
    values = np.asarray(segment_values, dtype=float)
    clean = np.asarray([v for v in values if not np.isnan(v)], dtype=float)
    n_points = int(clean.size)
    own = phase_i_baseline(clean, tier=tier, settle=settle)

    has_predecessor = previous_centre is not None and previous_sigma is not None

    if not has_predecessor:
        if own["sufficient"]:
            return {
                "mode": "full",
                "centre": own["centre"],
                "sigma_mr": own["sigma_mr"],
                "n_points": n_points,
                "settled": own["settled"],
            }
        return {
            "mode": "insufficient",
            "centre": None,
            "sigma_mr": None,
            "n_points": n_points,
            "settled": False,
        }

    if n_points < reestimate_count(tier):
        return {
            "mode": "provisional",
            "centre": float(previous_centre),
            "sigma_mr": float(previous_sigma),
            "n_points": n_points,
            "settled": False,
        }

    # Enough own clean points: replace the centre with the segment's own
    # estimate; sigma stays inherited until the full Phase I floor (task 3.3
    # governs the switch, evaluated by the caller via own["sufficient"]).
    if own["sufficient"]:
        return {
            "mode": "full",
            "centre": own["centre"],
            "sigma_mr": own["sigma_mr"],
            "n_points": n_points,
            "settled": own["settled"],
        }
    return {
        "mode": "reestimated",
        "centre": own["centre"],
        "sigma_mr": float(previous_sigma),
        "n_points": n_points,
        "settled": own["settled"],
    }
