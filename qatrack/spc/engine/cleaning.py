"""SPC detection engine — cleaning stage (change spc-engine, D3).

Cleaning order per design: per-series physical-range filter FIRST (cheap,
unambiguous — hazard values like 99999 or a stray 83.49 % where 3.49 % was
meant), then a robust Hampel filter *within segments only*. Hampel is never
applied across a genuine step: a window straddling the step flags the short
side as outliers and would erase the very change points detection exists for.

Pure-numpy and side-effect free; the persistence layer (tasks 3.5/3.7) maps
the returned masks onto ``SpcPoint.filtered`` / ``filter_reason``.
"""

import numpy as np

# Hampel consistency factor: MAD -> sigma for a normal distribution.
MAD_TO_SIGMA = 1.4826

DEFAULT_WINDOW = 21
DEFAULT_K = 3.0


def physical_range_mask(values, plausibility=None):
    """Boolean mask of values inside the series' physical range.

    ``plausibility`` is the merged per-series config ({"min": …, "max": …});
    a missing bound means that side is unbounded. No config -> keep all.
    """
    values = np.asarray(values, dtype=float)
    cfg = plausibility or {}
    vmin, vmax = cfg.get("min"), cfg.get("max")
    mask = np.ones(values.shape, dtype=bool)
    if values.size == 0:
        return mask
    if vmin is not None:
        mask &= values >= vmin
    if vmax is not None:
        mask &= values <= vmax
    return mask


def hampel_mask(values, window=DEFAULT_WINDOW, k=DEFAULT_K):
    """Boolean mask (True = keep) from a Hampel outlier filter.

    For each point the window is centred on it (shrunk at the segment edges)
    and the point is rejected when ``|x - median| > k * MAD_TO_SIGMA * MAD``.
    A zero MAD (constant window) rejects any point that differs from the
    median — a spike on a flat line is unambiguously an outlier.
    """
    values = np.asarray(values, dtype=float)
    n = values.size
    keep = np.ones(n, dtype=bool)
    if n == 0:
        return keep
    half = max(1, int(window) // 2)
    for i in range(n):
        lo, hi = max(0, i - half), min(n, i + half + 1)
        neighbourhood = values[lo:hi]
        median = np.median(neighbourhood)
        mad = np.median(np.abs(neighbourhood - median))
        if mad == 0.0:
            keep[i] = values[i] == median
            continue
        if abs(values[i] - median) > k * MAD_TO_SIGMA * mad:
            keep[i] = False
    return keep


def clean_segment(values, plausibility=None, hampel_window=None, hampel_k=None):
    """Clean one segment's raw values. Returns ``(values_clean, reasons)``.

    ``values_clean`` has NaN at rejected positions; ``reasons`` is a list of
    parallel strings ("" where kept, "physical range" / "hampel outlier"
    where rejected). Range filtering happens before Hampel, and Hampel sees
    only the range-passing values (rejected NaNs are ignored by the median
    and MAD computations via ``np.nanmedian``).
    """
    values = np.asarray(values, dtype=float)
    cfg = dict(plausibility or {})
    if hampel_window is None:
        hampel_window = int(cfg.get("hampel_window", DEFAULT_WINDOW))
    if hampel_k is None:
        hampel_k = float(cfg.get("hampel_k", DEFAULT_K))
    cfg.pop("hampel_window", None)
    cfg.pop("hampel_k", None)

    range_ok = physical_range_mask(values, cfg)
    # Hampel over range-passing values only; map its verdicts back by index.
    work = np.where(range_ok, values, np.nan)
    finite = ~np.isnan(work)
    keep = np.ones(values.shape, dtype=bool)
    if finite.any():
        hampel_keep = hampel_mask(work[finite], window=hampel_window, k=hampel_k)
        keep[np.flatnonzero(finite)] = hampel_keep

    reasons = []
    for ok_range, ok_hampel in zip(range_ok, keep):
        if not ok_range:
            reasons.append("physical range")
        elif not ok_hampel:
            reasons.append("hampel outlier")
        else:
            reasons.append("")
    values_clean = np.where(range_ok & keep, values, np.nan)
    return values_clean, reasons
