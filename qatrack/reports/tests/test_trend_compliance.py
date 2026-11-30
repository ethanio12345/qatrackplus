"""Tests for the trend & compliance reporting suite.

Covers scope exclusions (Ethos out), the trend engine (baseline/z-flags/
CUSUM/drift/tolerance conversion), tier selection guards (daily dormancy),
zip generation for both tiers, and every compliance section + zip output.
"""

import zipfile

import numpy as np
from django.test import TestCase
from django.utils import timezone

from qatrack.qa import models
from qatrack.qa.tests import utils
from qatrack.reports.qa_selection import LINAC_UNIT_TYPE_NAMES
from qatrack.reports.qc import compliance, scope, trend_engine, trend_reports
from qatrack.units.models import UnitType


def _freq(name):
    freq, _ = models.Frequency.objects.get_or_create(
        name=name,
        defaults={
            "slug": name.lower(),
            "nominal_interval": 1,
            "window_end": 1,
            "recurrences": "",
        },
    )
    return freq


def _linac(name="LA-test"):
    tipe, _ = UnitType.objects.get_or_create(name=LINAC_UNIT_TYPE_NAMES[0])
    return utils.create_unit(name=name, tipe=tipe)


def _numeric_suite(
    unit, name, n_values=10, value=1.0, tol=None, frequency_name="Daily", list_name=None
):
    """Create a UTC on ``unit`` running one numeric test with ``n_values`` TLIs."""
    test = utils.create_test(name=name, test_type=models.SIMPLE)
    tl = utils.create_test_list(name=list_name or (name + " list"))
    utils.create_test_list_membership(test_list=tl, test=test)
    tol = tol or utils.create_tolerance()
    utils.create_unit_test_collection(
        unit=unit, frequency=_freq(frequency_name), test_collection=tl
    )
    # create_unit_test_collection auto-creates the UnitTestInfo
    uti = models.UnitTestInfo.objects.get(unit=unit, test=test)
    if tol:
        uti.tolerance = tol
        uti.save()
    utc = models.UnitTestCollection.objects.get(unit=unit)
    base = timezone.now() - timezone.timedelta(days=n_values)
    for i in range(n_values):
        tli = utils.create_test_list_instance(unit_test_collection=utc)
        utils.create_test_instance(
            test_list_instance=tli,
            unit_test_info=uti,
            value=value + (i % 3) * 0.001,
            work_completed=base + timezone.timedelta(days=i),
        )
    return utc


class TestScope(TestCase):
    def setUp(self):
        self.linac = _linac("Coast-test")
        _linac("LA317-other")

    def test_ethos_unit_excluded(self):
        names = set(scope.trendable_units().values_list("name", flat=True))
        self.assertIn(self.linac.name, names)
        self.assertNotIn("LA317-other", names)

    def test_treatment_units_excludes_ethos(self):
        names = set(scope.treatment_units().values_list("name", flat=True))
        self.assertNotIn("LA317-other", names)

    def test_excluded_list_prefix(self):
        self.assertTrue(scope.is_excluded_list("5.Tmt.ET.W"))
        self.assertFalse(scope.is_excluded_list("5.Tmt.Linac.Monthly - Dosimetry"))

    def test_periodic_utcs_requires_recent_data(self):
        utc = _numeric_suite(self.linac, "Monthly Test", frequency_name="Monthly")
        found = set(scope.periodic_utcs().values_list("name", flat=True))
        self.assertIn(utc.name, found)

    def test_periodic_utcs_skips_dormant(self):
        _numeric_suite(self.linac, "Old Monthly", frequency_name="Monthly")
        # backdate the single TLI beyond the lookback
        cutoff = timezone.now() - timezone.timedelta(days=500)
        models.TestListInstance.objects.update(work_completed=cutoff)
        found = set(scope.periodic_utcs().values_list("name", flat=True))
        self.assertNotIn("Old Monthly list", found)


class TestTrendEngine(TestCase):
    def setUp(self):
        self.unit = _linac("TrendUnit")
        self.utc = _numeric_suite(self.unit, "6MV Dose Output", n_values=12)

    def _history(self):
        return trend_engine.fetch_numeric_history(self.utc)

    def test_fetch_numeric_history(self):
        hist = self._history()
        self.assertEqual(len(hist), 1)
        values = list(hist.values())[0]
        self.assertEqual(len(values), 12)

    def test_baseline_and_outlier_flag(self):
        test = list(self._history().keys())[0]
        hist = self._history()[test]
        dates = [h[0] for h in hist]
        values = [h[1] for h in hist]
        values[-1] = 99.0  # inject an outlier
        stats = trend_engine.analyse_series(
            self.utc, test, list(zip(dates, values, ["ok"] * 12))
        )
        self.assertEqual(stats.z_flags[-1], "action")
        self.assertEqual(stats.z_flags[:-1].count("ok"), 11)

    def test_cusum_detects_shift(self):
        rng = np.random.default_rng(42)
        base = list(rng.normal(1.0, 0.001, 40)) + list(rng.normal(1.01, 0.001, 40))
        highs, _ = trend_engine.cusum_off_control(base, 1.0, 0.001)
        self.assertTrue(any(highs[-10:]))

    def test_drift_units_percent_for_small_values(self):
        self.assertEqual(
            trend_engine.units_label_for("6MV Dose Output", [1.02, 1.03]), "%/month"
        )
        self.assertEqual(
            trend_engine.units_label_for("6MV Dose Output", [86.0, 87.0]), "value/month"
        )
        self.assertEqual(
            trend_engine.units_label_for("6MV Center (crossline)", [0.4, 0.5]),
            "mm/month",
        )

    def test_percent_tolerance_conversion(self):
        test = list(self._history().keys())[0]
        hist = self._history()[test]
        dates = [h[0] for h in hist]
        values = [1.0 + 0.001 * (i % 3) for i in range(12)]
        tol = utils.create_tolerance(
            tol_type=models.PERCENT, act_low=-2, tol_low=-1, tol_high=1, act_high=2
        )
        models.TestInstance.objects.all().update(tolerance=tol)
        stats = trend_engine.analyse_series(
            self.utc, test, list(zip(dates, values, ["ok"] * 12))
        )
        self.assertEqual(stats.tol_type, "percent")
        lines = dict(trend_engine.tolerance_lines(stats))
        # act_high 2% of baseline ~1.0 -> ~1.02 (converted, not raw 2.0)
        self.assertLess(lines["act high"], 1.05)
        self.assertGreater(lines["act low"], 0.95)

    def test_levey_jennings_png(self):
        test = list(self._history().keys())[0]
        stats = trend_engine.analyse_series(self.utc, test, self._history()[test])
        png = trend_engine.levey_jennings_png(stats)
        self.assertGreater(len(png), 1000)
        self.assertTrue(png.startswith(b"\x89PNG"))


class TestTierSelection(TestCase):
    def setUp(self):
        self.unit = _linac("TierUnit")

    def test_daily_dormancy_guard(self):
        # constancy UTC with data 200 days old must be skipped
        test = utils.create_test(name="6MV Dose Output dorm", test_type=models.SIMPLE)
        tl = utils.create_test_list(name="Daily Constancy Check dorm")
        utils.create_test_list_membership(test_list=tl, test=test)
        utils.create_unit_test_collection(
            unit=self.unit, frequency=_freq("Daily"), test_collection=tl
        )
        utc = models.UnitTestCollection.objects.get(unit=self.unit)
        uti = models.UnitTestInfo.objects.get(unit=self.unit, test=test)
        uti.tolerance = utils.create_tolerance()
        uti.save()
        tli = utils.create_test_list_instance(
            unit_test_collection=utc,
            work_completed=timezone.now() - timezone.timedelta(days=200),
        )
        utils.create_test_instance(
            test_list_instance=tli,
            unit_test_info=uti,
            value=1.0,
            work_completed=timezone.now() - timezone.timedelta(days=200),
        )
        pairs = trend_reports.select_units_and_utcs("daily", stale_days=90)
        self.assertNotIn(utc.pk, [c.pk for _, c in pairs])

    def test_units_filter(self):
        _numeric_suite(self.unit, "Monthly Filter", frequency_name="Monthly")
        pairs = trend_reports.select_units_and_utcs(
            "periodic", units_filter=["nonexistent"]
        )
        self.assertEqual(pairs, [])


class TestTrendZip(TestCase):
    def test_generate_daily_zip(self):
        unit = _linac("ZipUnit")
        _numeric_suite(
            unit,
            "6MV Dose Output zip",
            n_values=8,
            list_name="Daily Constancy Check zip",
        )
        zip_path, summary = trend_reports.generate_trend_reports(
            tier="daily", out_zip_path=None, make_mirror=False
        )
        self.assertEqual(summary["count"], 1)
        self.assertEqual(summary["n_warn"] + summary["n_action"], 0)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
        self.assertEqual(len([n for n in names if n.endswith(".pdf")]), 1)
        self.assertEqual(len([n for n in names if n.endswith(".csv")]), 1)


class TestCompliance(TestCase):
    def setUp(self):
        self.unit = _linac("CompUnit")

    def test_due_overdue(self):
        overdue = _numeric_suite(self.unit, "Overdue list", frequency_name="Monthly")
        models.UnitTestCollection.objects.filter(pk=overdue.pk).update(
            due_date=timezone.now() - timezone.timedelta(days=5)
        )
        rows = compliance.due_overdue_rows()
        match = [r for r in rows if r["unit"] == self.unit.name]
        self.assertEqual(len(match), 1)
        self.assertEqual(match[0]["status"], "OVERDUE")
        self.assertEqual(match[0]["days"], 5)

    def test_completion_compliance_late(self):
        _numeric_suite(self.unit, "Completion list", frequency_name="Monthly")
        due = timezone.now() - timezone.timedelta(days=3)
        completed = due + timezone.timedelta(days=1)
        models.TestListInstance.objects.update(due_date=due, work_completed=completed)
        rows = compliance.completion_compliance_rows(window_days=30)
        match = [r for r in rows if r["unit"] == self.unit.name][0]
        self.assertEqual(match["late"], match["n"])
        self.assertEqual(match["status"], "ACTION")

    def test_review_backlog(self):
        _numeric_suite(self.unit, "Backlog list", frequency_name="Monthly")
        models.TestListInstance.objects.update(all_reviewed=False)
        rows = compliance.review_backlog_rows()
        self.assertEqual(len(rows), models.TestListInstance.objects.count())

    def test_instrument_qc_includes_non_linac(self):
        other_type, _ = UnitType.objects.get_or_create(name="Ion Chamber")
        inst = utils.create_unit(name="Chamber-inst", tipe=other_type)
        utc = _numeric_suite(inst, "Chamber Q list", frequency_name="Quarterly")
        rows = compliance.instrument_qc_rows()
        self.assertTrue(any(r["list"] == utc.name for r in rows))
        # treatment units are not instruments
        self.assertFalse(any(r["unit"] == self.unit.name for r in rows))

    def test_mppg8b_conformance(self):
        _numeric_suite(
            self.unit, "5.Tmt.Linac.Monthly - Dosimetry", frequency_name="Monthly"
        )
        rows = compliance.mppg8b_conformance_rows()
        unit_rows = [r for r in rows if r["unit"] == self.unit.name]
        output_rows = [r for r in unit_rows if r["category"] == "Output/dose constancy"]
        self.assertEqual(len(output_rows), 1)
        # the Dosimetry list exists but has no test named like an output test,
        # so the suite is found (status OK/OVERDUE) rather than MISSING
        self.assertIn(output_rows[0]["status"], ("OK", "OVERDUE"))
        # IGRT category has no matching suite -> MISSING
        igrt = [r for r in unit_rows if r["category"].startswith("IGRT")]
        self.assertEqual(igrt[0]["status"], "MISSING")

    def test_generate_compliance_zip(self):
        _numeric_suite(self.unit, "Zip list", frequency_name="Monthly")
        zip_path, summary = compliance.generate_compliance_report(make_mirror=False)
        self.assertEqual(summary["count"], 1)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
        for expected in (
            "due_overdue.csv",
            "completion_compliance.csv",
            "review_backlog.csv",
            "instrument_qc.csv",
            "mppg8b_conformance.csv",
        ):
            self.assertIn(expected, names)
        self.assertEqual(len([n for n in names if n.endswith(".pdf")]), 1)

    def test_csv_writer_handles_datetimes(self):
        buf = compliance._csv("when", rows=[[timezone.now()]])
        self.assertIn(str(timezone.now().year), buf)


class TestRenderHelpers(TestCase):
    def test_fmt_none(self):
        from qatrack.reports.qc.render import _fmt

        self.assertEqual(_fmt(None), "-")
        self.assertEqual(_fmt("abc"), "abc")
        self.assertEqual(_fmt(1.23456, 2), "1.23")

    def test_table_html_cells_pass_html_through(self):
        # table_html passes cell HTML through (callers escape data with esc())
        from qatrack.reports.qc.render import esc, table_html

        html = table_html(["h"], [[esc("<script>")]])
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

        styled = table_html(["h"], [["<span class='ok'>OK</span>"]])
        self.assertIn("<span class='ok'>OK</span>", styled)

    def test_render_pdf_smoke(self):
        from qatrack.reports.qc.render import render_pdf

        pdf = render_pdf("Title", "subtitle", "<table><tr><td>x</td></tr></table>")
        self.assertGreater(len(pdf), 500)
        self.assertTrue(pdf.startswith(b"%PDF"))
