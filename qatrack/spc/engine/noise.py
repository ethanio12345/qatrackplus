"""SPC detection engine — noise-change detection (change spc-engine, D3 / 3.6).

A process can change its *noise* without moving its centre: a drifting MLC
calibration that widens leaf-position scatter, a flaky chamber, a failing
detector. That is a distinct clinical signal from a centre shift and gets its
own signal kind ("noise-changed"): >50 % change in σ_MR between consecutive
segments, in either direction.

The 50 % relative criterion works on the ratio, computed symmetrically
(after/before compared against both 1.5× and 1/1.5×) so an increase and a
decrease are equally reportable. Hampel + Nelson-cleaning upstream mean the
σ_MR estimates are already robust to spikes; a genuine variance regime change
survives both.
"""

import numpy as np

from qatrack.spc.engine.baselines import phase_i_baseline

NOISE_CHANGE_THRESHOLD = 0.5  # relative change (both directions)


def noise_change_ratio(sigma_before, sigma_after):
    """after/before ratio; None when either sigma is missing/zero."""
    if not sigma_before or not sigma_after:
        return None
    return float(sigma_after) / float(sigma_before)


def is_noise_change(sigma_before, sigma_after, threshold=NOISE_CHANGE_THRESHOLD):
    """True when σ changed by more than ``threshold`` (relative) either way."""
    ratio = noise_change_ratio(sigma_before, sigma_after)
    if ratio is None:
        return False
    return ratio > 1.0 + threshold or ratio < 1.0 - threshold


def segment_sigmas(values_by_segment, tier="daily"):
    """σ_MR per segment via the Phase I estimator (Nelson-cleaned).

    ``values_by_segment``: list of value arrays, one per consecutive segment.
    Returns the list of σ_MR estimates (None for segments too short).
    """
    sigmas = []
    for values in values_by_segment:
        baseline = phase_i_baseline(values, tier=tier)
        sigmas.append(baseline["sigma_mr"])
    return sigmas


def noise_changes(values_by_segment, tier="daily", threshold=NOISE_CHANGE_THRESHOLD):
    """Consecutive segment pairs whose σ changed beyond the threshold.

    Returns a list of ``(segment_index, ratio)`` for each flagged boundary;
    ``segment_index`` is the index of the LATER segment (the regime that
    changed). Both variance increases and decreases count.
    """
    sigmas = segment_sigmas(values_by_segment, tier=tier)
    flagged = []
    for i in range(1, len(sigmas)):
        before, after = sigmas[i - 1], sigmas[i]
        if is_noise_change(before, after, threshold=threshold):
            flagged.append((i, noise_change_ratio(before, after)))
    return flagged


def recent_noise_shift(
    recent_values,
    baseline_sigma,
    window=20,
    threshold=NOISE_CHANGE_THRESHOLD,
):
    """Has noise changed WITHIN a segment whose baseline is frozen?

    PELT does not split pure-variance regimes, so with settle-then-freeze
    baselines (design D10) a widening/tightening scatter inside a segment
    would otherwise stay invisible forever. This compares the recent moving
    range of the segment's tail against the FROZEN baseline sigma with the
    same relative criterion as the cross-segment rule.

    ``recent_values``: the segment's tail values (hampel-kept, oldest last).
    Returns ``(shifted, ratio)`` — ``ratio`` is None when there are too few
    points (< 6 kept values) or the baseline sigma is missing/zero.
    """
    values = np.asarray(recent_values, dtype=float)
    values = values[~np.isnan(values)][-window:]
    if values.size < 6 or not baseline_sigma:
        return False, None
    mr = np.abs(np.diff(values))
    recent_sigma = float(np.mean(mr)) / 1.128  # d2(2)
    ratio = noise_change_ratio(baseline_sigma, recent_sigma)
    if ratio is None:
        return False, None
    shifted = ratio > 1.0 + threshold or ratio < 1.0 - threshold
    return shifted, ratio
