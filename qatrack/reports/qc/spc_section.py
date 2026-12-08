"""Monthly SPC section for the trend report pack (change spc-engine, D7/6.5).

One PDF per machine added to the periodic (monthly-cadence) trend zip:

* trend-alert summary for the machine's series,
* annotated SPC charts (event markers via ``spc.charting`` — the legacy
  trend-engine renderer is untouched, so previously generated packs are
  unchanged), with crossing tables from the persisted forecasts,
* the period's event/adjustment ledger (confirmed events with amounts).

Legacy call sites pass ``include_spc=False``-equivalent defaults only in the
daily tier; the periodic tier gains the new zip entries while every existing
entry stays byte-identical (asserted by regression test).
"""

import logging

from django.db.models import Count, Q

from qatrack.reports.qc.render import esc, render_pdf, table_html
from qatrack.spc import charting, models
from qatrack.spc.notifications import trend_alert_label

logger = logging.getLogger("qatrack")

MAX_CHARTED_SERIES = 4


def _latest_forecasts(unit):
    rows, seen = [], set()
    qs = (
        models.SpcForecast.objects.filter(series__unit=unit, series__enabled=True)
        .select_related("series")
        .order_by("series_id", "-as_of")
    )
    for row in qs:
        if row.series_id not in seen:
            seen.add(row.series_id)
            rows.append(row)
    return rows


def _ledger_rows(unit, period_start, period_end):
    return list(
        models.SpcEvent.objects.filter(
            unit=unit,
            status=models.SpcEvent.STATUS_CONFIRMED,
            date__gte=period_start,
            date__lte=period_end,
        )
        .prefetch_related("affected_series")
        .order_by("date")
    )


def _pick_series(unit):
    """Series to chart: forecast-eligible/red-amber first, then most points."""
    return list(
        models.SpcSeries.objects.filter(enabled=True, unit=unit)
        .annotate(n=Count("points", filter=Q(points__filtered=False)))
        .order_by("-forecast_eligible", "-n")[:MAX_CHARTED_SERIES]
    )


def build_spc_section_html(unit, period_start, period_end):
    """The section's HTML body (testable without a PDF render)."""
    parts = []

    # trend-alert summary (forecast states, displayed as trend alerts — 2.10)
    forecasts = _latest_forecasts(unit)
    flagged = [r for r in forecasts if r.state in ("red", "amber")]
    if flagged:
        rows = [
            [
                esc(r.series.name),
                esc(trend_alert_label(r.state)),
                r.as_of.strftime("%Y-%m-%d"),
            ]
            for r in flagged
        ]
        parts.append("<h3>Trend alerts</h3>")
        parts.append(
            table_html(
                ["Series", "Trend alert", "As of"],
                rows,
                classes=[r.state for r in flagged],
            )
        )
    else:
        parts.append(
            "<h3>Trend alerts</h3><p class='ok'>No trend alerts this period.</p>"
        )

    # annotated charts + crossing tables
    for series in _pick_series(unit):
        try:
            png = charting.series_chart_png(series)
        except Exception:  # noqa: BLE001 — one chart must not break the pack
            logger.exception("SPC chart render failed for %s", series.slug)
            continue
        parts.append(f"<h3>{esc(series.name)}</h3>")
        parts.append(
            f"<img src='{charting.png_data_uri(png)}' style='width:100%' alt='{esc(series.name)}'/>"
        )
        row = next((r for r in forecasts if r.series_id == series.id), None)
        if row is not None and row.levels:
            headers = ["Level", "P(≤7 d)", "P(≤30 d)", "Median", "Earliest"]
            rows = [
                [
                    esc(level),
                    f"{rec['p_within_7d']:.2f}",
                    f"{rec['p_within_30d']:.2f}",
                    esc(rec.get("median_date") or "—"),
                    esc(rec.get("p05_date") or "—"),
                ]
                for level, rec in sorted(row.levels.items())
            ]
            parts.append(table_html(headers, rows))
        elif not series.forecast_eligible:
            parts.append("<p class='muted'>Not forecast.</p>")

    # period event / adjustment ledger
    events = _ledger_rows(unit, period_start, period_end)
    parts.append("<h3>Event / adjustment ledger</h3>")
    if events:
        rows = [
            [
                ev.date.strftime("%Y-%m-%d"),
                esc(ev.get_type_display()),
                esc(
                    ", ".join(sorted(s.name for s in ev.affected_series.all())[:4])
                    + (
                        f" (+{ev.affected_series.count() - 4} more)"
                        if ev.affected_series.count() > 4
                        else ""
                    )
                ),
                esc(
                    f"{ev.adjustment_amount:.4g}"
                    if ev.adjustment_amount is not None
                    else "—"
                ),
                esc((ev.note or "")[:80]),
            ]
            for ev in events
        ]
        parts.append(
            table_html(["Date", "Event", "Series", "Adjustment", "Note"], rows)
        )
    else:
        parts.append("<p class='muted'>No confirmed events in this period.</p>")

    return "\n".join(parts)


def build_spc_section_pdf(unit, period_start, period_end):
    """The section as PDF bytes (None when the unit has no SPC series)."""
    if not models.SpcSeries.objects.filter(enabled=True, unit=unit).exists():
        return None
    body = build_spc_section_html(unit, period_start, period_end)
    subtitle = "%s &mdash; %s to %s" % (
        esc(unit.name),
        period_start.strftime("%d %b %Y"),
        period_end.strftime("%d %b %Y"),
    )
    return render_pdf("SPC Monthly Section", subtitle, body)


def add_spc_sections(files, units, period_start, period_end):
    """Add one SPC PDF per unit (with SPC data) to the pack's files dict."""
    added = 0
    for unit in units:
        try:
            pdf = build_spc_section_pdf(unit, period_start, period_end)
        except Exception:  # noqa: BLE001 — the section must not break the pack
            logger.exception("SPC section render failed for %s", unit.name)
            continue
        if pdf:
            files[f"spc_month_{unit.name}.pdf"] = pdf
            added += 1
    return added
