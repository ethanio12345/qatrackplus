"""SPC detection engine — segmentation (change spc-engine, D3 / task 3.2).

Event-known boundaries (confirmed calibration/re-baseline events) are hard
constraints: PELT never crosses them. Within each event-free stretch the
statistical change-point search runs PELT with an "rbf" cost on the *cleaned*
values, with a tier-aware ``min_size`` so tiny segments (and the phantom
boundaries they generate) are never proposed:

* daily 10 · weekly 6 · monthly 5 · quarterly 4

Detected change points become candidate events (phase 4); here they are just
indices into the series' point list.
"""

import numpy as np
import ruptures as rpt

TIER_MIN_SIZE = {
    "daily": 10,
    "weekly": 6,
    "monthly": 5,
    "quarterly": 4,
}

DEFAULT_MIN_SIZE = 10

# PELT candidate subsampling (design D9): jump=1 is exact but costs 20-25x
# more; on series longer than this threshold jump=10 gives the same
# boundaries within 1-3 points. The nightly verification slice re-checks with
# the production setting and records any drift, so the approximation is
# self-monitoring.
JUMP_THRESHOLD = 300
JUMP_LARGE = 10


def min_size_for_tier(tier):
    """Tier-aware minimum segment length (points)."""
    return TIER_MIN_SIZE.get(tier, DEFAULT_MIN_SIZE)


def jump_for_length(n):
    """PELT jump setting: exact below the threshold, subsampled above it."""
    return JUMP_LARGE if n > JUMP_THRESHOLD else 1


def _pelt_indices(values, min_size, jump=None):
    """PELT change-point indices (start-of-new-segment convention) or []."""
    signal = np.asarray(values, dtype=float)
    if signal.size < 2 * min_size:
        return []  # too short for even two minimal segments
    if jump is None:
        jump = jump_for_length(signal.size)
    algo = rpt.Pelt(model="rbf", min_size=min_size, jump=jump).fit(
        signal.reshape(-1, 1)
    )
    breakpoints = algo.predict(pen=10)
    # ruptures returns the end-of-segment indices (last one == n); interior
    # values are the change points.
    return [int(b) for b in breakpoints[:-1]]


def segment_points(
    cleaned_values,
    tier="daily",
    event_boundaries=(),
    jump=None,
):
    """Segment one series' cleaned values. Returns sorted segment boundaries.

    ``event_boundaries``: indices where known events (e.g. MPC re-baselines)
    force a segment start. They are always boundaries; PELT runs independently
    within each event-delimited stretch and its proposals are added only when
    they respect ``min_size`` on both sides. ``jump`` fixes the PELT candidate
    subsampling for ALL stretches (design D9: pass ``jump_for_length`` of the
    whole series so tail and full paths use the same setting); None decides
    per stretch by length.

    Returns the list of segment start indices, always beginning with 0
    (empty input -> []).
    """
    values = np.asarray(cleaned_values, dtype=float)
    n = values.size
    if n == 0:
        return []

    boundaries = {0}
    forced = sorted({int(b) for b in event_boundaries if 0 < int(b) < n})
    boundaries.update(forced)
    min_size = min_size_for_tier(tier)

    edges = forced + [n]
    start = 0
    for edge in edges:
        stretch = values[start:edge]
        for cp in _pelt_indices(stretch, min_size, jump=jump):
            boundaries.add(start + cp)
        start = edge

    return sorted(boundaries)
