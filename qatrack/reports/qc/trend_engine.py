"""Trend / SPC engine for constancy-style QA data.

Fetches numeric TestInstance history for a UnitTestCollection and produces:

* baseline control limits (mean / sigma from a stable window)
* per-point z-score flags (warn at |z|>2, action at |z|>3)
* drift slope (value per month, OLS)
* CUSUM off-control detection (standard h=5, k=0.5 scheme)
* Levey-Jennings PNG charts via matplotlib (Agg backend)

Tolerance evaluation always uses the tolerances already configured in QATrack+
(:class:`qatrack.qa.models.Tolerance` via each TestInstance snapshot); this
module never hardcodes guideline values. MPPG 8.b is cited as the framing
document in the rendered reports.

Method references: TG-142 / MPPG 8.b tolerance philosophy; Grattan & Hounsell
(PMB 56:N11, 2011) output-drift expectations; Binny et al. (JACMP 17(1), 2016)
and JACMP 14(1) (2013) SPC methodology.
"""

import base64
import io
import logging
from collections import namedtuple

import matplotlib

matplotlib.use("Agg")  # noqa: S702 - headless rendering only

import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from qatrack.qa import models  # noqa: E402

logger = logging.getLogger("qatrack")

# CUSUM parameters (standard SPC scheme: k=0.5 sigma allowance, h=5 sigma limit)
CUSUM_K = 0.5
CUSUM_H = 5.0

# z-score flag thresholds
WARN_Z = 2.0
ACTION_Z = 3.0

# A single analysed test series
SeriesStats = namedtuple(
    "SeriesStats",
    [
        "test_name",
        "unit_name",
        "list_name",
        "dates",
        "values",
        "pass_fails",
        "baseline_n",
        "baseline_mean",
        "baseline_sigma",
        "last_value",
        "last_date",
        "z_flags",
        "tol_flags",
        "cusum_high",
        "cusum_low",
        "drift_per_month",
        "n_points",
        "n_action",
        "n_warn",
        "tolerance_name",
        "tol_type",
        "act_low",
        "act_high",
        "tol_low",
        "tol_high",
        "units_label",
    ],
)


def fetch_numeric_history(utc, test=None, window_start=None, window_end=None):
    """Return ``{test: [(date, value, pass_fail), ...]}`` for numeric values in a UTC.

    Only TestInstances belonging to completed TestListInstances of ``utc`` are
    included. Skipped instances and NULL numeric values are dropped. Results
    are ordered oldest -> newest.
    """
    qs = models.TestInstance.objects.filter(
        test_list_instance__unit_test_collection=utc,
        test_list_instance__in_progress=False,
        skipped=False,
        value__isnull=False,
    ).order_by("work_completed", "pk")

    if test is not None:
        qs = qs.filter(unit_test_info__test=test)
    if window_start is not None:
        qs = qs.filter(work_completed__gte=window_start)
    if window_end is not None:
        qs = qs.filter(work_completed__lte=window_end)

    history = {}
    for ti in qs.iterator():
        test_obj = ti.unit_test_info.test
        history.setdefault(test_obj, []).append(
            (ti.work_completed, ti.value, ti.pass_fail)
        )
    return history


def tolerance_lines(stats):
    """Return plot-ready tolerance/action lines as ``(label, y_value)``.

    PERCENT-type tolerances are stored as percentages of the reference value;
    on the chart they are converted to absolute values using the baseline mean
    as the reference approximation so the lines sit on the data's scale.
    """
    percent = (getattr(stats, "tol_type", None) or "") == "percent"
    ref = stats.baseline_mean if (percent and stats.baseline_mean is not None) else None
    lines = []
    for label, value in (
        ("act low", stats.act_low),
        ("tol low", stats.tol_low),
        ("tol high", stats.tol_high),
        ("act high", stats.act_high),
    ):
        if value is None:
            continue
        if ref is not None:
            value = ref * (1.0 + value / 100.0)
        lines.append((label, value))
    return lines


def compute_baseline(values, pass_fails, baseline_n=60):
    """Return (mean, sigma) from a stable baseline window of the series.

    Baseline = the most recent ``baseline_n`` points that did not breach the
    action level per the stored pass/fail; falls back to all non-action points
    and finally to every point. Returns (None, None) when fewer than 5 points
    are available.
    """
    clean = [v for v, pf in zip(values, pass_fails) if pf not in ("action",)]
    pool = clean[-baseline_n:] if len(clean) >= baseline_n else clean
    if len(pool) < 5:
        pool = values[-baseline_n:]
    if len(pool) < 5:
        return None, None
    arr = np.asarray(pool, dtype=float)
    return float(arr.mean()), float(arr.std(ddof=1))


def z_flags(values, mean, sigma):
    """Return per-point flags: 'action' |z|>3, 'warn' |z|>2, else 'ok'."""
    if mean is None or not sigma:
        return ["none"] * len(values)
    flags = []
    for v in values:
        z = abs((v - mean) / sigma)
        if z > ACTION_Z:
            flags.append("action")
        elif z > WARN_Z:
            flags.append("warn")
        else:
            flags.append("ok")
    return flags


def cusum_off_control(values, mean, sigma):
    """Return (high_flags, low_flags) using a two-sided CUSUM scheme."""
    if mean is None or not sigma:
        return [False] * len(values), [False] * len(values)
    ch = cl = 0.0
    highs, lows = [], []
    for v in values:
        z = (v - mean) / sigma
        ch = max(0.0, ch + z - CUSUM_K)
        cl = max(0.0, cl - z - CUSUM_K)
        highs.append(ch > CUSUM_H)
        lows.append(cl > CUSUM_H)
    return highs, lows


def drift_per_month(dates, values):
    """OLS slope of value vs time expressed per month (30.44 days)."""
    if len(values) < 3:
        return None
    x = np.array([d.timestamp() for d in dates], dtype=float) / 86400.0
    y = np.asarray(values, dtype=float)
    if np.ptp(x) == 0:
        return None
    slope, _ = np.polyfit(x, y, 1)
    return float(slope * 30.44)


def units_label_for(test_name, values=None):
    """Guess a display unit for the drift column from the test name / values.

    ``%/month`` is only used when the series actually looks like a percentage
    (e.g. output constancy stored as % of baseline). Raw detector readings
    (which happen to have "output" in the name) get ``value/month``.
    """
    lowered = (test_name or "").lower()
    looks_percent = False
    if values:
        med = float(np.median(np.abs(np.asarray(values, dtype=float))))
        looks_percent = 0.0 < med <= 15.0
    if (
        "output" in lowered or "dose" in lowered or "constancy" in lowered
    ) and looks_percent:
        return "%/month"
    if "center" in lowered or "field width" in lowered or "shift" in lowered:
        return "mm/month"
    if "frequency" in lowered:
        return "Hz/month"
    return "value/month"


def analyse_series(utc, test, history, baseline_n=60):
    """Build a :class:`SeriesStats` for one test's history list."""
    dates = [h[0] for h in history]
    values = [h[1] for h in history]
    pass_fails = [h[2] for h in history]

    mean, sigma = compute_baseline(values, pass_fails, baseline_n=baseline_n)
    zflags = z_flags(values, mean, sigma)
    cusum_h, cusum_l = cusum_off_control(values, mean, sigma)
    slope = drift_per_month(dates, values)

    last_ti_tolerance = None
    tol = (
        models.TestInstance.objects.filter(
            test_list_instance__unit_test_collection=utc, unit_test_info__test=test
        )
        .select_related("tolerance")
        .order_by("-work_completed", "-pk")
        .first()
    )
    if tol is not None:
        last_ti_tolerance = tol.tolerance

    tol_flags = [
        "action" if pf == "action" else ("tolerance" if pf == "tolerance" else "ok")
        for pf in pass_fails
    ]

    return SeriesStats(
        test_name=test.name,
        unit_name=utc.unit.name,
        list_name=utc.name,
        dates=dates,
        values=values,
        pass_fails=pass_fails,
        baseline_n=len(
            [v for v, pf in zip(values, pass_fails) if pf not in ("action",)][
                -baseline_n:
            ]
        ),
        baseline_mean=mean,
        baseline_sigma=sigma,
        last_value=values[-1],
        last_date=dates[-1],
        z_flags=zflags,
        tol_flags=tol_flags,
        cusum_high=cusum_h,
        cusum_low=cusum_l,
        drift_per_month=slope,
        n_points=len(values),
        n_action=zflags.count("action") + tol_flags.count("action"),
        n_warn=zflags.count("warn") + tol_flags.count("tolerance"),
        tolerance_name=getattr(last_ti_tolerance, "name", None) or "-",
        tol_type=getattr(last_ti_tolerance, "type", None),
        act_low=getattr(last_ti_tolerance, "act_low", None),
        act_high=getattr(last_ti_tolerance, "act_high", None),
        tol_low=getattr(last_ti_tolerance, "tol_low", None),
        tol_high=getattr(last_ti_tolerance, "tol_high", None),
        units_label=units_label_for(test.name, values),
    )


def levey_jennings_png(stats, width=8.6, height=2.6, dpi=110):
    """Render a Levey-Jennings control chart for ``stats``; return PNG bytes."""
    fig, ax = plt.subplots(figsize=(width, height), dpi=dpi)

    x = mdates.date2num(stats.dates)
    y = np.asarray(stats.values, dtype=float)
    ax.plot(x, y, "-", color="#1f77b4", lw=0.9, zorder=2)
    colors = {
        "ok": "#1f77b4",
        "warn": "#ff9d00",
        "action": "#d62728",
        "none": "#1f77b4",
    }
    sizes = {"ok": 12, "warn": 22, "action": 30, "none": 12}
    for flag in ("ok", "warn", "action", "none"):
        idx = [i for i, f in enumerate(stats.z_flags) if f == flag]
        if idx:
            ax.scatter(
                x[idx],
                y[idx],
                s=sizes[flag],
                c=colors[flag],
                zorder=3,
                label=flag if flag != "none" else None,
            )
    # tolerance breaches get a red ring
    breach = [i for i, f in enumerate(stats.tol_flags) if f == "action"]
    if breach:
        ax.scatter(
            x[breach],
            y[breach],
            s=90,
            facecolors="none",
            edgecolors="#d62728",
            zorder=4,
        )

    mean = stats.baseline_mean
    sigma = stats.baseline_sigma
    if mean is not None and sigma:
        ax.axhline(mean, color="#2ca02c", lw=0.8, ls="-", label="baseline")
        for mult, style in ((1, ":"), (2, "--"), (3, "--")):
            ax.axhline(mean + mult * sigma, color="#7f7f7f", lw=0.6, ls=style)
            ax.axhline(mean - mult * sigma, color="#7f7f7f", lw=0.6, ls=style)
        ax.text(
            x[0],
            mean + 2 * sigma,
            " +2\u03c3",
            fontsize=5.5,
            color="#7f7f7f",
            va="bottom",
        )
        ax.text(
            x[0],
            mean - 2 * sigma,
            " \u22122\u03c3",
            fontsize=5.5,
            color="#7f7f7f",
            va="top",
        )
        ax.text(x[0], mean, " baseline", fontsize=5.5, color="#2ca02c", va="bottom")

    for label, value in tolerance_lines(stats):
        ax.axhline(value, color="#d62728", lw=0.7, ls="-.")
        ax.text(x[0], value, " %s" % label, fontsize=5.5, color="#d62728", va="bottom")

    ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=3, maxticks=7))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %y"))
    ax.tick_params(labelsize=6.5)
    ax.set_title(stats.test_name, fontsize=8, loc="left")
    ax.grid(alpha=0.25, lw=0.4)
    handles, labels = ax.get_legend_handles_labels()
    if labels:
        ax.legend(
            fontsize=5.5, loc="upper right", ncol=min(4, len(labels)), frameon=False
        )
    fig.tight_layout(pad=0.4)

    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def png_as_data_uri(png_bytes):
    """Encode PNG bytes as an inline ``data:`` URI for HTML/WeasyPrint."""
    return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
