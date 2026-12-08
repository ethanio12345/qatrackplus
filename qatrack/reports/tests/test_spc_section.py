"""Monthly SPC trend-pack section tests (change spc-engine, task 6.5)."""

import datetime
import zipfile
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.reports.qc import spc_section, trend_reports
from qatrack.reports.tests.test_trend_compliance import _linac, _numeric_suite
from qatrack.spc import models as spc_models

FIXED_NOW = timezone.make_aware(datetime.datetime(2026, 11, 15, 10, 30))


def _spc_series(unit, name="beamgroup_beamoutputchange_per_6x", centre=0.4):
    test = qa_utils.create_test(name=name)
    series = spc_models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=spc_models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{spc_models.SpcSeries.KIND_RAW}",
        name=name,
        tier=spc_models.SpcSeries.TIER_DAILY,
        forecast_eligible=True,
    )
    segment = spc_models.SpcSegment.objects.create(
        series=series,
        valid_from=timezone.make_aware(datetime.datetime(2026, 9, 1)),
        source=spc_models.SpcSegment.SOURCE_INITIAL,
        centre=centre,
        sigma_mr=0.05,
        n_points=30,
    )
    t = timezone.make_aware(datetime.datetime(2026, 9, 1))
    for i in range(30):
        t += datetime.timedelta(hours=24)
        spc_models.SpcPoint.objects.create(
            series=series,
            segment=segment,
            work_completed=t,
            value_raw=centre,
            value_clean=centre,
        )
    return series


def _confirmed_event(unit, series, date=None, adjustment=0.35):
    event = spc_models.SpcEvent.objects.create(
        unit=unit,
        date=date or datetime.date(2026, 10, 20),
        type=spc_models.SpcEvent.TYPE_MACHINE_CALIBRATION,
        source=spc_models.SpcEvent.SOURCE_MANUAL,
        status=spc_models.SpcEvent.STATUS_CONFIRMED,
        adjustment_amount=adjustment,
        note="Output adjustment after replacement",
    )
    event.affected_series.add(series)
    return event


class TestSectionHtml(TestCase):
    def setUp(self):
        self.unit = _linac("SPC-sec")
        self.series = _spc_series(self.unit)
        self.event = _confirmed_event(self.unit, self.series)
        spc_models.SpcForecast.objects.create(
            series=self.series,
            as_of=timezone.now(),
            state=spc_models.SpcForecast.STATE_AMBER,
            levels={
                "0.01": {
                    "p_within_7d": 0.1,
                    "p_within_30d": 0.4,
                    "median_date": None,
                    "p05_date": None,
                }
            },
        )

    def test_html_contains_annotations_ledger_and_crossings(self):
        html = spc_section.build_spc_section_html(
            self.unit,
            datetime.date(2026, 10, 1),
            datetime.date(2026, 11, 1),
        )
        assert "data:image/png;base64," in html  # annotated chart embedded
        assert "Machine calibration" in html  # ledger row (type display)
        assert "0.35" in html  # the adjustment amount
        assert (
            "Output adjustment after repanelcement".replace(
                "repanelcement", "replacement"
            )
            in html
        )  # note text
        assert "0.01" in html and "0.40" in html  # crossing table row
        assert "Trend alerts" in html  # trend-alert summary heading
        assert "trend alert (medium)" in html  # displayed state wording
        assert "Red / amber" not in html  # no clinical red/amber wording

    def test_empty_unit_no_series(self):
        from qatrack.qa.tests import utils as qa_utils

        empty = qa_utils.create_unit(name="SPC-empty")
        assert spc_section.build_spc_section_pdf(empty, None, None) is None


class TestPackIntegration(TestCase):
    def setUp(self):
        self.unit = _linac("SPC-pack")
        # a periodic-cadence suite so the unit renders in the pack
        self.utc = _numeric_suite(
            self.unit, "Monthly SPC suite", n_values=12, frequency_name="Monthly"
        )
        self.series = _spc_series(self.unit)
        self.event = _confirmed_event(self.unit, self.series)

    def _generate(self, include_spc):
        with (
            mock.patch(
                "qatrack.reports.qc.trend_reports.timezone.now", return_value=FIXED_NOW
            ),
            mock.patch(
                "qatrack.reports.qc.render.timezone.now", return_value=FIXED_NOW
            ),
        ):
            zip_path, summary = trend_reports.generate_trend_reports(
                tier="periodic",
                out_zip_path="/tmp/opencode/spc_pack_test.zip",
                units_filter=[self.unit.name],
                make_mirror=False,
                include_spc=include_spc,
            )
        with zipfile.ZipFile(zip_path) as zf:
            entries = {name: zf.read(name) for name in zf.namelist()}
        return summary, entries

    def test_zip_gains_spc_section_legacy_entries_identical(self):
        summary_off, entries_off = self._generate(include_spc=False)
        summary_on, entries_on = self._generate(include_spc=True)

        spc_names = [n for n in entries_on if n.startswith("spc_month_")]
        assert spc_names == [f"spc_month_{self.unit.name}.pdf"]
        assert summary_on["spc_sections"] == [self.unit.name]
        # every legacy entry is byte-identical with and without the section
        for name, data in entries_off.items():
            assert entries_on[name] == data, name
        # and the section PDF is a real PDF
        assert entries_on[spc_names[0]][:5] == b"%PDF-"

    def test_daily_tier_has_no_spc_sections(self):
        """The auto rule: daily tier never carries the SPC section."""
        with (
            mock.patch(
                "qatrack.reports.qc.trend_reports.timezone.now", return_value=FIXED_NOW
            ),
            mock.patch(
                "qatrack.reports.qc.render.timezone.now", return_value=FIXED_NOW
            ),
        ):
            _zip_path, summary_daily = trend_reports.generate_trend_reports(
                tier="daily",
                out_zip_path="/tmp/opencode/spc_pack_daily.zip",
                units_filter=[self.unit.name],
                make_mirror=False,
            )
        assert summary_daily["spc_sections"] == []
