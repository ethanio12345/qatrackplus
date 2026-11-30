"""QA compliance & oversight report (Package A).

Sections:

1. **Due & Overdue QC** — active UTCs past due (or due soon), with days
   overdue and assignee.
2. **Completion compliance** — per unit/frequency: % of sessions completed on
   or before the due date over the compliance window.
3. **Review backlog** — completed but unreviewed TestListInstances, by age.
4. **Instrument QC status** — non-linac instruments (chambers, electrometers,
   thermometers, ...): last done / next due / status.
5. **MPPG 8.b conformance** — per treatment unit, the guideline's critical
   test categories mapped onto the implemented QATrack+ suites (list, frequency,
   tolerance coverage, last done, status). Framing reference: AAPM MPPG 8.b
   (JACMP 24(10), 2023); IGRT rows per MPPG 2.b (JACMP 18(6), 2021).

Produces ``qa_compliance_{date}.zip`` containing the PDF plus one CSV per
section, mirrored to the network drive.
"""

import csv
import logging
import zipfile
from io import StringIO

from django.db.models import Max
from django.utils import timezone

from qatrack.qa import models
from qatrack.reports.qa_archive import _resolve_zip_path, copy_to_mirror
from qatrack.reports.qc import scope
from qatrack.reports.qc.render import esc, render_pdf, table_html

logger = logging.getLogger("qatrack")

DEFAULT_COMPLIANCE_WINDOW_DAYS = 90

# MPPG 8.b critical-test categories mapped to QATrack+ name fragments.
# Each row: (category, list-name fragments, test-name fragments, note)
MPPG8B_CATEGORIES = (
    (
        "Output/dose constancy",
        ("Dosimetry", "Constancy Output"),
        ("Dose Output", "Output"),
        "MPPG 8.b Table: output",
    ),
    (
        "Energy constancy",
        ("Dosimetry", "Constancy Output"),
        ("Energy",),
        "MPPG 8.b Table: energy (PDD10/TPR20,10)",
    ),
    (
        "Profiles: flatness / symmetry / field width / centre",
        ("Dosimetry", "Constancy Output"),
        ("Flatness", "Symmetry", "Field Width", "Center"),
        "MPPG 8.b Table: profile",
    ),
    ("MLC", ("MLC",), (), "MPPG 8.b Table: MLC"),
    ("IGRT / imaging coincidence", ("IGRT",), (), "MPPG 8.b + MPPG 2.b"),
    (
        "Safety & mechanical",
        ("Safety", "Mechanical"),
        (),
        "MPPG 8.b Tables: safety/mechanical",
    ),
)


def due_overdue_rows(soon_days=7):
    """Rows for the Due & Overdue section (ordered most-overdue first)."""
    now = timezone.now()
    soon = now + timezone.timedelta(days=soon_days)
    rows = []
    qs = (
        models.UnitTestCollection.objects.filter(active=True, unit__active=True)
        .exclude(unit__name__in=scope.EXCLUDED_UNITS_EXACT)
        .exclude(unit__name__istartswith="LA317")
        .select_related("unit", "frequency", "assigned_to")
        .filter(due_date__lte=soon)
        .order_by("due_date")
    )
    for utc in qs:
        overdue_days = (now - utc.due_date).days if utc.due_date else None
        if overdue_days is not None and overdue_days >= 0:
            status = "OVERDUE"
        else:
            status = "DUE SOON"
        rows.append(
            {
                "unit": utc.unit.name,
                "list": utc.name,
                "frequency": utc.frequency.name if utc.frequency else "-",
                "due": utc.due_date,
                "days": overdue_days,
                "assigned": utc.assigned_to.name if utc.assigned_to else "-",
                "status": status,
            }
        )
    return rows


def completion_compliance_rows(window_days=DEFAULT_COMPLIANCE_WINDOW_DAYS):
    """Per (unit, frequency) on-time completion stats over the window."""
    now = timezone.now()
    start = now - timezone.timedelta(days=window_days)
    tlis = (
        models.TestListInstance.objects.filter(
            work_completed__gte=start,
            in_progress=False,
        )
        .exclude(unit_test_collection__unit__name__in=scope.EXCLUDED_UNITS_EXACT)
        .exclude(unit_test_collection__unit__name__istartswith="LA317")
        .select_related("unit_test_collection__unit", "unit_test_collection__frequency")
    )
    buckets = {}
    for tli in tlis:
        utc = tli.unit_test_collection
        key = (utc.unit.name, utc.frequency.name if utc.frequency else "-")
        b = buckets.setdefault(key, {"n": 0, "late": 0})
        b["n"] += 1
        if tli.due_date and tli.work_completed and tli.work_completed > tli.due_date:
            b["late"] += 1
    rows = []
    for (unit, freq), b in sorted(buckets.items()):
        on_time = 100.0 * (b["n"] - b["late"]) / b["n"] if b["n"] else 0.0
        rows.append(
            {
                "unit": unit,
                "frequency": freq,
                "n": b["n"],
                "late": b["late"],
                "on_time_pct": on_time,
                "status": (
                    "OK" if on_time >= 90 else ("LATE" if on_time >= 70 else "ACTION")
                ),
            }
        )
    return rows


def review_backlog_rows():
    """Completed-but-unreviewed TLIs ordered oldest first."""
    cutoff = timezone.now() - timezone.timedelta(days=365)
    tlis = (
        models.TestListInstance.objects.filter(
            all_reviewed=False, in_progress=False, work_completed__gte=cutoff
        )
        .exclude(unit_test_collection__unit__name__in=scope.EXCLUDED_UNITS_EXACT)
        .exclude(unit_test_collection__unit__name__istartswith="LA317")
        .select_related("unit_test_collection__unit", "test_list")
        .order_by("work_completed")
    )
    rows = []
    for tli in tlis:
        age = (timezone.now() - tli.work_completed).days
        status = "ACTION" if age > 28 else ("LATE" if age > 14 else "WARN")
        rows.append(
            {
                "unit": tli.unit_test_collection.unit.name,
                "list": tli.test_list.name,
                "work_completed": tli.work_completed,
                "age_days": age,
                "status": status,
            }
        )
    return rows


def instrument_qc_rows():
    """QC status for non-treatment instruments (chambers, electrometers, ...)."""
    treatment = set(scope.treatment_units().values_list("pk", flat=True))
    now = timezone.now()
    rows = []
    utcs = (
        models.UnitTestCollection.objects.filter(active=True, unit__active=True)
        .exclude(unit__pk__in=treatment)
        .exclude(unit__name__in=scope.EXCLUDED_UNITS_EXACT)
        .exclude(unit__name__istartswith="LA317")
        .select_related("unit", "frequency")
        .order_by("unit__name", "name")
    )
    for utc in utcs:
        last = (
            utc.testlistinstance_set.filter(in_progress=False)
            .order_by("-work_completed")
            .values_list("work_completed", flat=True)
            .first()
        )
        due = utc.due_date
        if due and due < now:
            status = "OVERDUE"
        elif last is None:
            status = "MISSING"
        else:
            status = "OK"
        rows.append(
            {
                "unit": utc.unit.name,
                "list": utc.name,
                "frequency": utc.frequency.name if utc.frequency else "-",
                "last_done": last,
                "due": due,
                "status": status,
            }
        )
    return rows


def mppg8b_conformance_rows():
    """MPPG 8.b critical-test-category conformance per treatment unit."""
    rows = []
    for unit in scope.treatment_units():
        utcs = list(
            models.UnitTestCollection.objects.filter(unit=unit, active=True)
            .exclude(name__istartswith="5.Tmt.ET")
            .select_related("frequency")
        )
        last_by_utc = dict(
            models.TestListInstance.objects.filter(
                unit_test_collection__in=[u.pk for u in utcs], in_progress=False
            )
            .values_list("unit_test_collection")
            .annotate(last=Max("work_completed"))
        )
        for category, list_frags, _test_frags, note in MPPG8B_CATEGORIES:
            matches = [
                utc
                for utc in utcs
                if any(frag.lower() in utc.name.lower() for frag in list_frags)
            ]
            if not matches:
                rows.append(
                    {
                        "unit": unit.name,
                        "category": category,
                        "list": "-",
                        "frequency": "-",
                        "tol_cov": None,
                        "last_done": None,
                        "status": "MISSING",
                        "note": note,
                    }
                )
                continue
            # prefer the matching suite with the most recent activity
            best = max(matches, key=lambda u: last_by_utc.get(u.pk) or EPOCH_MIN)
            cov = _tolerance_coverage(unit, _utc_test_list_pks(best))
            last = last_by_utc.get(best.pk)
            now = timezone.now()
            if last is None:
                status = "MISSING"
            elif best.due_date and best.due_date < now:
                status = "OVERDUE"
            else:
                status = "OK"
            rows.append(
                {
                    "unit": unit.name,
                    "category": category,
                    "list": best.name,
                    "frequency": best.frequency.name if best.frequency else "-",
                    "tol_cov": cov,
                    "last_done": last,
                    "status": status,
                    "note": note,
                }
            )
    return rows


def _utc_test_list_pks(utc):
    """Return the test-list pks behind a UTC (TestList or TestListCycle)."""
    obj = utc.tests_object
    if obj is None:
        return []
    if isinstance(obj, models.TestList):
        return [obj.pk]
    if hasattr(obj, "test_lists"):
        return list(obj.test_lists.values_list("pk", flat=True))
    return []


EPOCH_MIN = timezone.datetime.min.replace(tzinfo=timezone.utc)


def _tolerance_coverage(unit, test_list_pks):
    """Fraction of the unit's active numeric tests in ``test_list_pks`` with a tolerance."""
    if not test_list_pks:
        return None
    utis = models.UnitTestInfo.objects.filter(
        unit=unit,
        active=True,
        test__testlistmembership__test_list__in=test_list_pks,
    ).distinct()
    total = utis.filter(test__type__in=("simple", "upload")).count()
    if not total:
        # fall back: all tests in the suite
        total = utis.count()
    if not total:
        return None
    with_tol = utis.filter(tolerance__isnull=False).count()
    return 100.0 * with_tol / total


# ---------------------------------------------------------------- rendering


def _due_overdue_html(rows):
    if not rows:
        return (
            "<div class='flagbox ok'>Nothing due or overdue in the next 7 days.</div>"
        )
    classes, data = [], []
    for r in rows:
        data.append(
            [
                esc(r["unit"]),
                esc(r["list"]),
                esc(r["frequency"]),
                _d(r["due"]),
                str(r["days"] if r["days"] is not None else "-"),
                esc(r["assigned"]),
                "<span class='%s'>%s</span>"
                % (r["status"].replace(" ", ""), r["status"]),
            ]
        )
        classes.append("action" if r["status"] == "OVERDUE" else "warn")
    return table_html(
        [
            "Unit",
            "QC suite",
            "Frequency",
            "Due",
            "Days overdue",
            "Assigned to",
            "Status",
        ],
        data,
        classes=classes,
    )


def _compliance_html(rows):
    if not rows:
        return "<div class='none'>No completed sessions in window.</div>"
    classes, data = [], []
    for r in rows:
        data.append(
            [
                esc(r["unit"]),
                esc(r["frequency"]),
                str(r["n"]),
                str(r["late"]),
                "%.1f%%" % r["on_time_pct"],
                "<span class='%s'>%s</span>" % (r["status"].lower(), r["status"]),
            ]
        )
        classes.append(r["status"].lower())
    return table_html(
        ["Unit", "Frequency", "Sessions", "Late", "On-time %", "Status"],
        data,
        classes=classes,
    )


def _backlog_html(rows):
    if not rows:
        return "<div class='flagbox ok'>No unreviewed sessions. Review backlog clear.</div>"
    classes, data = [], []
    for r in rows[:120]:
        data.append(
            [
                esc(r["unit"]),
                esc(r["list"]),
                _d(r["work_completed"]),
                str(r["age_days"]),
                "<span class='%s'>%s</span>" % (r["status"].lower(), r["status"]),
            ]
        )
        classes.append(r["status"].lower())
    suffix = (
        ""
        if len(rows) <= 120
        else "<div class='meta'>...and %d more.</div>" % (len(rows) - 120)
    )
    return (
        table_html(
            ["Unit", "QC suite", "Completed", "Age (days)", "Status"],
            data,
            classes=classes,
        )
        + suffix
    )


def _instrument_html(rows):
    if not rows:
        return "<div class='none'>No instrument QC assignments.</div>"
    classes, data = [], []
    for r in rows:
        data.append(
            [
                esc(r["unit"]),
                esc(r["list"]),
                esc(r["frequency"]),
                _d(r["last_done"]),
                _d(r["due"]),
                "<span class='%s'>%s</span>" % (r["status"].lower(), r["status"]),
            ]
        )
        classes.append(r["status"].lower())
    return table_html(
        ["Instrument (unit)", "QC suite", "Frequency", "Last done", "Due", "Status"],
        data,
        classes=classes,
    )


def _mppg8b_html(rows):
    by_unit = {}
    for r in rows:
        by_unit.setdefault(r["unit"], []).append(r)
    out = []
    for unit, unit_rows in sorted(by_unit.items()):
        classes, data = [], []
        for r in unit_rows:
            cov = "-" if r["tol_cov"] is None else "%.0f%%" % r["tol_cov"]
            data.append(
                [
                    esc(r["category"]),
                    esc(r["list"]),
                    esc(r["frequency"]),
                    cov,
                    _d(r["last_done"]),
                    "<span class='%s'>%s</span>" % (r["status"].lower(), r["status"]),
                ]
            )
            classes.append(r["status"].lower())
        out.append("<h3>%s</h3>" % esc(unit))
        out.append(
            table_html(
                [
                    "MPPG 8.b category",
                    "Implemented suite",
                    "Frequency",
                    "Tolerance coverage",
                    "Last done",
                    "Status",
                ],
                data,
                classes=classes,
            )
        )
    return "".join(out)


def _d(dt):
    return dt.strftime("%d %b %Y") if dt else "-"


def generate_compliance_report(
    out_zip_path=None, window_days=DEFAULT_COMPLIANCE_WINDOW_DAYS, make_mirror=True
):
    """Render the compliance PDF + section CSVs and zip them.

    Returns ``(zip_path, summary)`` (same contract as the other report packs).
    """
    now = timezone.now()
    due_rows = due_overdue_rows()
    comp_rows = completion_compliance_rows(window_days)
    backlog = review_backlog_rows()
    instrument_rows = instrument_qc_rows()
    mppg_rows = mppg8b_conformance_rows()

    body = []
    body.append("<h2>1. Due &amp; Overdue QC</h2>")
    body.append(_due_overdue_html(due_rows))
    body.append("<h2>2. Completion compliance (%d days)</h2>" % window_days)
    body.append(_compliance_html(comp_rows))
    body.append("<h2>3. Review backlog (completed, unreviewed)</h2>")
    body.append(_backlog_html(backlog))
    body.append("<h2>4. Instrument QC status</h2>")
    body.append(_instrument_html(instrument_rows))
    body.append("<div class='pagebreak'></div>")
    body.append("<h2>5. MPPG 8.b conformance by treatment unit</h2>")
    body.append(_mppg8b_html(mppg_rows))

    n_overdue = sum(1 for r in due_rows if r["status"] == "OVERDUE")
    n_backlog_action = sum(1 for r in backlog if r["status"] == "ACTION")
    subtitle = (
        "Overview of QC scheduling, completion, review and MPPG 8.b conformance. "
        "%d overdue suite(s); %d session(s) unreviewed &gt;28 days."
        % (n_overdue, n_backlog_action)
    )
    pdf_bytes = render_pdf("QA Compliance Report", esc(subtitle), "".join(body))

    zip_name = "qa_compliance_%s.zip" % now.strftime("%Y-%m-%d")
    zip_path = _resolve_zip_path(out_zip_path, zip_name)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("qa_compliance_%s.pdf" % now.strftime("%Y-%m-%d"), pdf_bytes)
        zf.writestr(
            "due_overdue.csv",
            _csv(
                "unit",
                "list",
                "frequency",
                "due",
                "days_overdue",
                "assigned",
                "status",
                rows=[
                    [
                        r["unit"],
                        r["list"],
                        r["frequency"],
                        r["due"],
                        r["days"],
                        r["assigned"],
                        r["status"],
                    ]
                    for r in due_rows
                ],
            ),
        )
        zf.writestr(
            "completion_compliance.csv",
            _csv(
                "unit",
                "frequency",
                "sessions",
                "late",
                "on_time_pct",
                "status",
                rows=[
                    [
                        r["unit"],
                        r["frequency"],
                        r["n"],
                        r["late"],
                        round(r["on_time_pct"], 1),
                        r["status"],
                    ]
                    for r in comp_rows
                ],
            ),
        )
        zf.writestr(
            "review_backlog.csv",
            _csv(
                "unit",
                "list",
                "work_completed",
                "age_days",
                "status",
                rows=[
                    [
                        r["unit"],
                        r["list"],
                        r["work_completed"],
                        r["age_days"],
                        r["status"],
                    ]
                    for r in backlog
                ],
            ),
        )
        zf.writestr(
            "instrument_qc.csv",
            _csv(
                "unit",
                "list",
                "frequency",
                "last_done",
                "due",
                "status",
                rows=[
                    [
                        r["unit"],
                        r["list"],
                        r["frequency"],
                        r["last_done"],
                        r["due"],
                        r["status"],
                    ]
                    for r in instrument_rows
                ],
            ),
        )
        zf.writestr(
            "mppg8b_conformance.csv",
            _csv(
                "unit",
                "category",
                "list",
                "frequency",
                "tolerance_coverage_pct",
                "last_done",
                "status",
                "note",
                rows=[
                    [
                        r["unit"],
                        r["category"],
                        r["list"],
                        r["frequency"],
                        None if r["tol_cov"] is None else round(r["tol_cov"], 1),
                        r["last_done"],
                        r["status"],
                        r["note"],
                    ]
                    for r in mppg_rows
                ],
            ),
        )

    summary = {
        "label": now.strftime("%Y-%m-%d"),
        "zip_path": zip_path,
        "zip_name": zip_name,
        "count": 1,
        "n_overdue": n_overdue,
        "n_backlog": len(backlog),
        "n_backlog_action": n_backlog_action,
        "rendered": [{"unit": "(all)", "arcname": zip_name}],
        "skipped": [],
    }
    logger.info(
        "QA compliance report: %d overdue, %d unreviewed (zip %s)",
        n_overdue,
        len(backlog),
        zip_name,
    )
    if make_mirror:
        copy_to_mirror(zip_path)
    return zip_path, summary


def _csv(*headers, rows=()):
    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([v.isoformat() if hasattr(v, "isoformat") else v for v in row])
    return buf.getvalue()
