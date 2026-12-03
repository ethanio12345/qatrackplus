"""Tier-driven trend reports: daily constancy (B) and periodic roll-ups (C).

Two tiers share this engine:

``daily``    the unit's current *Daily Constancy* suite (linacs + DXR), default
             lookback ~13 months. Levey-Jennings charts with baseline control
             limits, drift and CUSUM flags.
``periodic`` Monthly/Quarterly/Semi-Annual/Annual suites plus the CT/MRI/HDR
             list families, default lookback ~26 months.

Each tier produces one PDF + one CSV per unit, zipped as
``{tier}_trends_{label}.zip`` in the pdf folder and mirrored to the network
drive. Trend methodology lives in :mod:`qatrack.reports.qc.trend_engine`.
"""

import csv
import logging
import re
import zipfile
from io import StringIO

from django.db.models import Max
from django.utils import timezone
from django.utils.text import slugify

from qatrack.qa import models
from qatrack.reports.qa_archive import _resolve_zip_path, copy_to_mirror
from qatrack.reports.qc import scope, trend_engine
from qatrack.reports.qc.render import esc, render_pdf, trend_section

logger = logging.getLogger("qatrack")

DAILY_LOOKBACK_DAYS = 395
PERIODIC_LOOKBACK_DAYS = 795

# Tests worth trending inside a daily-constancy suite (matched on fragments).
DAILY_TREND_TEST_PATTERNS = (
    r"dose output",
    r"output$",
    r"energy factor",
    r"energy constancy",
    r"center \(crossline\)",
    r"center \(inline\)",
    r"field width",
    r"flatness",
    r"symmetry",
)

# Cap tests per unit per tier so a junk suite cannot explode the render time.
MAX_TESTS_PER_UNIT = 60


def _wants_daily_test(test_name):
    lowered = (test_name or "").lower()
    return any(re.search(p, lowered) for p in DAILY_TREND_TEST_PATTERNS)


def select_units_and_utcs(tier, units_filter=None, stale_days=90):
    """Return ordered ``(unit, utc)`` pairs for the requested tier.

    ``stale_days`` applies to the daily tier: a unit whose Daily Constancy UTC
    has no data within this many days is skipped (dormant units should not
    generate nightly trend PDFs).
    """
    if tier == "daily":
        pairs = scope.daily_constancy_utcs()
        if stale_days and pairs:
            cutoff = timezone.now() - timezone.timedelta(days=stale_days)
            last_by_utc = dict(
                models.TestListInstance.objects.filter(
                    unit_test_collection__in=[c.pk for _, c in pairs], in_progress=False
                )
                .values_list("unit_test_collection")
                .annotate(last=Max("work_completed"))
            )
            pairs = [
                (u, c)
                for u, c in pairs
                if last_by_utc.get(c.pk) and last_by_utc[c.pk] >= cutoff
            ]
    else:
        pairs = [(utc.unit, utc) for utc in scope.periodic_utcs()]
    if units_filter:
        wanted = {u.lower() for u in units_filter}
        pairs = [(u, c) for u, c in pairs if u.name.lower() in wanted]
    return pairs


def generate_trend_reports(
    tier="daily",
    out_zip_path=None,
    lookback_days=None,
    units_filter=None,
    make_mirror=True,
    include_spc=None,
):
    """Render one trend PDF + CSV per unit for ``tier`` and zip them.

    Returns ``(zip_path, summary)`` where ``summary`` carries per-unit render
    results, flag totals and skip reasons (same contract as the QA archive).
    ``include_spc`` (task 6.5): adds a per-machine SPC Monthly Section PDF to
    the zip; defaults to True for the periodic (monthly-cadence) tier, off
    for daily. Existing per-unit entries are untouched either way.
    """
    if include_spc is None:
        include_spc = tier != "daily"
    now = timezone.now()
    lookback = lookback_days or (
        DAILY_LOOKBACK_DAYS if tier == "daily" else PERIODIC_LOOKBACK_DAYS
    )
    window_start = now - timezone.timedelta(days=lookback)
    label = now.strftime("%Y-%m")

    rendered = []
    rendered_units = []
    skipped = []
    files = {}

    for unit, utc in select_units_and_utcs(tier, units_filter):
        try:
            unit_files, n_tests, flag_counts = _render_unit(
                unit, utc, window_start, now
            )
        except Exception as e:  # noqa: BLE001
            logger.exception(
                "Trend render failed for unit %s (%s tier)", unit.name, tier
            )
            skipped.append({"unit": unit.name, "utc": utc.name, "reason": str(e)})
            continue

        if n_tests == 0:
            skipped.append(
                {"unit": unit.name, "utc": utc.name, "reason": "no numeric trend tests"}
            )
            continue

        for arcname, data in unit_files.items():
            files[arcname] = data
        rendered.append(
            {
                "unit": unit.name,
                "utc": utc.name,
                "n_tests": n_tests,
                "n_action": flag_counts["action"],
                "n_warn": flag_counts["warn"],
            }
        )
        rendered_units.append(unit)

    zip_name = "%s_trends_%s.zip" % (tier, label)
    zip_path = _resolve_zip_path(out_zip_path, zip_name)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, data in files.items():
            zf.writestr(arcname, data)

    spc_units_added = []
    if include_spc:
        from qatrack.reports.qc import spc_section

        with zipfile.ZipFile(zip_path, "a", zipfile.ZIP_DEFLATED) as zf:
            for unit in sorted({u for u in rendered_units}, key=lambda u: u.name):
                try:
                    pdf = spc_section.build_spc_section_pdf(
                        unit, window_start.date(), now.date()
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("SPC section failed for %s", unit.name)
                    continue
                if pdf:
                    zf.writestr(f"spc_month_{unit.name}.pdf", pdf)
                    spc_units_added.append(unit.name)

    summary = {
        "tier": tier,
        "label": label,
        "window_start": window_start,
        "zip_path": zip_path,
        "zip_name": zip_name,
        "count": len(rendered),
        "n_action": sum(r["n_action"] for r in rendered),
        "n_warn": sum(r["n_warn"] for r in rendered),
        "rendered": rendered,
        "skipped": skipped,
        "spc_sections": spc_units_added,
    }
    logger.info(
        "Trend reports (%s) %s: %d units rendered, %d skipped, %d action flags",
        tier,
        label,
        len(rendered),
        len(skipped),
        summary["n_action"],
    )
    if make_mirror:
        copy_to_mirror(zip_path)
    return zip_path, summary


def _render_unit(unit, utc, window_start, now):
    """Render the per-unit PDF + CSV; returns (files_dict, n_tests, flag_counts)."""
    history = trend_engine.fetch_numeric_history(utc, window_start=window_start)

    if utc.name.lower().startswith(scope.DAILY_CONSTANCY_PREFIX.lower()):
        history = {t: h for t, h in history.items() if _wants_daily_test(t.name)}

    # newest suite first; cap number of trended tests
    ordered = sorted(history.items(), key=lambda kv: kv[1][-1][0], reverse=True)
    ordered = ordered[:MAX_TESTS_PER_UNIT]

    stats_list = [
        trend_engine.analyse_series(utc, test, hist) for test, hist in ordered
    ]

    pngs = {}
    body = []
    flag_rows = []
    counts = {"action": 0, "warn": 0}

    for stats in stats_list:
        png = trend_engine.levey_jennings_png(stats)
        pngs[stats.test_name] = png
        body.append(trend_section(stats, trend_engine.png_as_data_uri(png)))
        counts["action"] += stats.n_action
        counts["warn"] += stats.n_warn
        if stats.n_action:
            flag_rows.append(
                [esc(stats.test_name), stats.n_action, stats.n_warn, "ACTION"]
            )
        elif stats.n_warn:
            flag_rows.append(
                [esc(stats.test_name), stats.n_action, stats.n_warn, "WARN"]
            )

    subtitle = "%s &mdash; %s &mdash; window %s to %s" % (
        esc(unit.name),
        esc(utc.name),
        window_start.strftime("%d %b %Y"),
        now.strftime("%d %b %Y"),
    )

    summary_html = ""
    if flag_rows:
        summary_html = (
            "<div class='flagbox action'>%d test(s) with action-level flags; "
            "%d with warnings. Review the flagged tests below before the next QA session.</div>"
            % (counts["action"], counts["warn"])
        )
        from qatrack.reports.qc.render import table_html

        summary_html += table_html(
            ["Test", "n action", "n warn", "Status"],
            flag_rows,
            classes=[r[3] for r in flag_rows],
        )
    else:
        summary_html = (
            "<div class='flagbox ok'>No action-level flags in this window. "
            "All trended tests within &plusmn;3&sigma; of baseline and configured tolerances.</div>"
        )

    pdf_bytes = render_pdf(
        "QA Trend Report (%s)"
        % (
            "Daily Constancy"
            if utc.name.lower().startswith("daily constancy")
            else utc.frequency.name if utc.frequency else "Periodic"
        ),
        subtitle,
        summary_html + "<div class='pagebreak'></div>" + "".join(body),
    )

    # Per-suite naming: a unit can have several periodic UTCs, so the list
    # slug must be part of the name to avoid zip-entry collisions.
    suite_slug = slugify(utc.name)[:40]
    csv_name = "%s_%s_history.csv" % (slugify(unit.name), suite_slug)
    csv_bytes = _unit_csv(unit, stats_list).encode("utf-8")

    pdf_name = "%s_%s_trends_%s.pdf" % (
        slugify(unit.name),
        suite_slug,
        now.strftime("%Y-%m"),
    )
    files = {pdf_name: pdf_bytes, csv_name: csv_bytes}
    return files, len(stats_list), counts


def _unit_csv(unit, stats_list):
    """Long-format history CSV for one unit (all trended tests)."""
    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "unit",
            "test_list",
            "test",
            "work_completed",
            "value",
            "stored_pass_fail",
            "z_flag",
            "tolerance_flag",
            "cusum_high",
            "cusum_low",
            "baseline_mean",
            "baseline_sigma",
            "drift_per_month",
            "drift_units",
        ]
    )
    for stats in stats_list:
        for i, (dt, value) in enumerate(zip(stats.dates, stats.values)):
            writer.writerow(
                [
                    unit.name,
                    stats.list_name,
                    stats.test_name,
                    dt.isoformat(),
                    value,
                    stats.pass_fails[i],
                    stats.z_flags[i],
                    stats.tol_flags[i],
                    stats.cusum_high[i],
                    stats.cusum_low[i],
                    stats.baseline_mean,
                    stats.baseline_sigma,
                    stats.drift_per_month,
                    stats.units_label,
                ]
            )
    return buf.getvalue()
