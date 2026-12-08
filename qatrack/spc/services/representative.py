"""Representative output levels (change spc-clinical-boards, task 2.6, D4).

The unit representative-output panel reuses the EWMA the engine already
stores per point (λ = 0.2, half-life ≈ 3 d — the best measured one-step
predictor for the array):

* **level** — the latest stored point EWMA;
* **expected today** — the previous point's EWMA;
* **innovation** — (reading − expected) / spread;
* **spread** — trailing RMSE of (reading − previous EWMA) over the last 60
  clean points;
* **level uncertainty** — spread × √(λ/(2−λ)), the EWMA steady-state factor;
* **unit common mode** — the average of the unit's per-energy levels (a
  weighted mean: σ of the mean = √(Σσ²)/n);
* **array-vs-MPC agreement** — the array and MPC common modes for the same
  day against the combined spread (√(σ_array² + σ_mpc²)); |z| ≤ 2 agrees.

Computed per request from SpcPoint rows batched per unit (≈ 70 live series
× 60 points — trivial; design D4); no new models, no migration. An
instrument is stale when it has no reading within its expected cadence
(7 days daily, 45 days monthly — the clinical service's windows).
"""

import datetime
import math
from dataclasses import dataclass, field

from django.utils import timezone

from qatrack.spc import models
from qatrack.spc.engine.monitor import EWMA_LAMBDA
from qatrack.spc.services.clinical import STALE_AFTER

#: trailing residuals (reading − previous EWMA) feeding the spread
SPREAD_POINTS = 60

#: |innovation| above this marks the day unusual (≈ 95% two-sided)
UNUSUAL_INNOVATION = 2.0

#: |z| at or below this is instrument agreement
AGREE_Z = 2.0

VERDICT_TYPICAL = "typical"
VERDICT_UNUSUAL = "unusual"
VERDICT_NO_DATA = "no_data"


@dataclass
class RepresentativeLevel:
    """One series' one-step representative state (an instrument×energy row)."""

    series_pk: int
    instrument: str
    energy: str
    tier: str = "daily"
    reading: float | None = None
    level: float | None = None  # latest stored EWMA
    expected_today: float | None = None  # previous point's EWMA
    innovation: float | None = None
    spread: float | None = None
    level_uncertainty: float | None = None
    basis: int = 0  # residuals behind the spread
    as_of: datetime.datetime | None = None
    stale: bool = False
    stale_after_days: int | None = None
    verdict: str = VERDICT_NO_DATA
    reasons: list = field(default_factory=list)


@dataclass
class CommonMode:
    """The unit-level common mode: average of the per-energy levels."""

    level: float
    spread: float  # σ of the mean = √(Σσ²)/n over the levels' uncertainties
    n: int
    as_of: datetime.datetime | None = None
    stale: bool = False


def representative_levels(series_list, now=None):
    """Representative state per series.

    Returns ``{series.pk: RepresentativeLevel}``. Series needing the spread
    read their trailing clean points (SPREAD_POINTS + 1 each — the design's
    "trivial" budget); the read is per series, batched per unit by the
    caller.
    """
    now = now or timezone.now()
    out = {}
    for series in series_list:
        out[series.pk] = _representative(series, now)
    return out


def _representative(series, now):
    cadence = STALE_AFTER.get(series.tier, 7)
    level = RepresentativeLevel(
        series_pk=series.pk,
        instrument=series.name,
        energy=series.energy or "",
        tier=series.tier,
        stale_after_days=cadence,
    )
    points = list(
        models.SpcPoint.objects.filter(
            series=series,
            filtered=False,
            value_clean__isnull=False,
        )
        .order_by("-work_completed", "-id")
        .values_list("id", "work_completed", "value_clean", "ewma")[: SPREAD_POINTS + 1]
    )
    if not points:
        level.stale = True
        return level

    newest = points[0]
    level.as_of = newest[1]
    level.reading = newest[2]
    level.level = newest[3]
    age = now - newest[1]
    level.stale = age > datetime.timedelta(days=cadence)

    # trailing residuals: reading_i − ewma_{i−1} over the clean points,
    # newest-first list walked pairwise (previous point = the next older one)
    residuals = []
    expected = None
    for (pid, wc, value, ewma), (_pid_prev, _wc_prev, _v_prev, ewma_prev) in zip(
        points, points[1:]
    ):
        if ewma_prev is None:
            break  # the pairwise chain needs stored EWMAs on both points
        residuals.append(value - ewma_prev)
        if expected is None:
            expected = ewma_prev
    level.expected_today = expected
    level.basis = len(residuals)
    if residuals:
        level.spread = math.sqrt(sum(r * r for r in residuals) / len(residuals))
        level.level_uncertainty = level.spread * math.sqrt(
            EWMA_LAMBDA / (2.0 - EWMA_LAMBDA)
        )
    if expected is None or not residuals or not level.spread or level.reading is None:
        level.verdict = VERDICT_NO_DATA
        level.reasons.append("no usable EWMA chain")
        return level
    level.innovation = (level.reading - expected) / level.spread
    level.verdict = (
        VERDICT_UNUSUAL
        if abs(level.innovation) > UNUSUAL_INNOVATION
        else VERDICT_TYPICAL
    )
    return level


def common_mode(levels, now=None):
    """The unit common mode across the given representative levels.

    A weighted mean over the instruments' levels: the level is the plain
    average and the spread the σ of that mean, √(Σσ²)/n (independent
    instrument estimates). ``None`` when fewer than one usable level.
    """
    usable = [
        lv for lv in levels if lv.level is not None and lv.level_uncertainty is not None
    ]
    if not usable:
        return None
    n = len(usable)
    mean = sum(lv.level for lv in usable) / n
    spread = math.sqrt(sum(lv.level_uncertainty**2 for lv in usable)) / n
    dates = [lv.as_of for lv in usable if lv.as_of is not None]
    as_of = max(dates) if dates else None
    stale = all(lv.stale for lv in usable)
    return CommonMode(level=mean, spread=spread, n=n, as_of=as_of, stale=stale)


def agreement(array_levels, mpc_levels):
    """Array-vs-MPC same-day agreement row (D4).

    Compares the two common modes against the combined spread. ``verdict``
    is ``agree`` when |z| ≤ 2; ``same_day`` flags whether both sides' last
    readings carry the same local date. ``None`` when either side lacks a
    usable common mode.
    """
    cm_a = common_mode(array_levels)
    cm_m = common_mode(mpc_levels)
    if cm_a is None or cm_m is None or not cm_a.spread or not cm_m.spread:
        return None
    delta = cm_a.level - cm_m.level
    combined = math.sqrt(cm_a.spread**2 + cm_m.spread**2)
    z = delta / combined
    same_day = bool(
        cm_a.as_of
        and cm_m.as_of
        and timezone.localtime(cm_a.as_of).date()
        == timezone.localtime(cm_m.as_of).date()
    )
    return {
        "array_cm": cm_a.level,
        "mpc_cm": cm_m.level,
        "array_spread": cm_a.spread,
        "mpc_spread": cm_m.spread,
        "delta": delta,
        "combined_spread": combined,
        "z": z,
        "same_day": same_day,
        "verdict": "agree" if abs(z) <= AGREE_Z else "disagree",
    }
