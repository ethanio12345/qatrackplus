"""SPC series chart PNG rendering (change spc-engine, D11 / task 6.1).

Draws the SPC history for one series: clean values coloured by their stored
signal status, per-segment centre + three-sigma limit steps, confirmed-event
markers, and (when a forecast row exists) the selected model's simulated
median + 80 % band over the next 30 working days.

Deliberately built on ``matplotlib.figure.Figure`` + the Agg canvas rather
than pyplot: pyplot's global figure/state machinery is what the legacy
``trend_engine`` renderer uses, and the byte-identical legacy guarantee
(task 6.1) requires that SPC rendering cannot perturb it.
"""

import base64
import io

import numpy as np
from matplotlib import dates as mdates
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

STATUS_COLORS = {
    "ok": "#1f77b4",
    "warn": "#ff9d00",
    "action": "#d62728",
}
DEFAULT_COLOR = "#1f77b4"


def _segment_limits_axhlines(ax, segments, x_last):
    """Per-segment centre + 3σ limit steps (x values as date2num floats)."""
    bounds = [mdates.date2num(s.valid_from) for s in segments] + [float(x_last)]
    for i, seg in enumerate(segments):
        if seg.centre is None or seg.sigma_mr is None:
            continue
        x0 = bounds[i]
        x1 = bounds[i + 1]
        for y, color, lw in (
            (seg.centre, "#2ca02c", 0.9),
            (seg.centre + 3.0 * seg.sigma_mr, "#7f7f7f", 0.6),
            (seg.centre - 3.0 * seg.sigma_mr, "#7f7f7f", 0.6),
        ):
            ax.plot(
                [x0, x1],
                [y, y],
                color=color,
                lw=lw,
                ls="-" if color == "#2ca02c" else "--",
                zorder=2,
            )


def series_chart_png(
    series,
    events=None,
    band=None,
    overlay=None,
    thresholds=None,
    width=9.5,
    height=3.4,
    dpi=110,
):
    """Render the series' SPC chart; return PNG bytes.

    ``events``: optional list of dates to mark (confirmed/calibration). Use
    only non-future, explained events to keep the chart readable.
    ``band``: optional (dates, lo, median, hi) forecast arrays from the
    selected model's simulation.
    ``overlay``: optional {"rows": [(work_completed, value), ...], "label":
    str} of a correlated second series drawn in a distinct colour on the
    same axes (task 2.8) — for same-scale companion measurements.
    ``thresholds``: optional list of {"label", "y", "color", "ls"} labelled
    horizontal threshold lines (e.g. the myQA tolerance/action levels).
    """
    rows = list(
        series.points.filter(filtered=False)
        .order_by("work_completed", "id")
        .values_list("work_completed", "value_clean", "id")
    )
    signals = {
        s.point_id: s.status for s in series.signals.all().only("point_id", "status")
    }

    fig = Figure(figsize=(width, height), dpi=dpi)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)

    if not rows:
        ax.text(0.5, 0.5, "no data", ha="center", va="center", transform=ax.transAxes)
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        return buf.getvalue()

    x = np.array([mdates.date2num(w) for w, _v, _i in rows])
    y = np.array([float(v) if v is not None else np.nan for _w, v, _i in rows])
    statuses = [signals.get(pid, "ok") for _w, _v, pid in rows]

    segments = list(series.segments.order_by("valid_from"))
    x_last = x[-1] + (x[-1] - x[-2] if len(x) > 1 else 30.0)
    _segment_limits_axhlines(ax, segments, x_last)

    for status, color in STATUS_COLORS.items():
        idx = [i for i, s in enumerate(statuses) if s == status]
        if idx:
            sizes = 14 if status == "ok" else 26
            ax.scatter(
                x[idx],
                y[idx],
                s=sizes,
                c=color,
                zorder=3,
                label=status if status != "ok" else None,
            )

    for th in thresholds or []:
        ax.axhline(
            float(th["y"]),
            color=th.get("color", "#9467bd"),
            lw=0.9,
            ls=th.get("ls", "--"),
            zorder=1.5,
        )
        ax.annotate(
            th["label"],
            xy=(0.99, float(th["y"])),
            xycoords=("axes fraction", "data"),
            fontsize=5.5,
            color=th.get("color", "#9467bd"),
            ha="right",
            va="bottom",
        )
    if thresholds:
        ax.axhline(np.nan, color="#9467bd", ls="--", lw=0.9, label="tolerance")

    overlay_rows = (overlay or {}).get("rows") or []
    if overlay_rows:
        ox = np.array([mdates.date2num(w) for w, _v in overlay_rows])
        oy = np.array([float(v) if v is not None else np.nan for _w, v in overlay_rows])
        ax.scatter(
            ox,
            oy,
            s=12,
            c="#ff7f0e",
            marker="^",
            zorder=2.5,
            alpha=0.85,
            label=(overlay or {}).get("label") or "overlay",
        )

    for event in events or []:
        ax.axvline(mdates.date2num(event), color="#555555", lw=0.8, ls=":", zorder=1)
    if events:
        ax.axvline(np.nan, color="#555555", ls=":", lw=0.8, label="event")

    if band is not None:
        band_dates, lo, med, hi = band
        bx = np.array([mdates.date2num(d) for d in band_dates])
        ax.fill_between(bx, lo, hi, color="#1f77b4", alpha=0.15, zorder=1)
        ax.plot(bx, med, color="#1f77b4", lw=1.0, ls="--", label="forecast")

    ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=3, maxticks=7))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %y"))
    ax.tick_params(labelsize=6.5)
    ax.set_title(f"{series.unit.name} — {series.name}", fontsize=8, loc="left")
    ax.grid(alpha=0.25, lw=0.4)
    handles, labels = ax.get_legend_handles_labels()
    if labels:
        ax.legend(
            fontsize=5.5, loc="upper left", ncol=min(4, len(labels)), frameon=False
        )
    fig.autofmt_xdate(rotation=0, ha="center")
    fig.tight_layout(pad=0.4)

    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    return buf.getvalue()


def png_data_uri(png_bytes):
    """PNG bytes -> data URI (mirrors trend_engine.png_as_data_uri)."""
    return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
