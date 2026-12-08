"""Lookup page tests (change spc-clinical-boards, task 2.11).

The lookup surface finds ANY tracked series (retired lists, hidden units,
lanes outside the dashboard defaults) by unit/name/area/tier/period, opens
the chart, and exports the readings as CSV within a date range. Permission
gated to the chart-view permission.
"""

import datetime

from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models


def _series(unit, name, tier="daily"):
    """A tracked series (no UTC — unattributed slugs are lookup-visible)."""
    test = qa_utils.create_test(name=name)
    return models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=tier,
        enabled=True,
    )


def _point(series, when, value=1.0, filtered=False):
    return models.SpcPoint.objects.create(
        series=series,
        work_completed=when,
        value_raw=value,
        value_clean=value,
        filtered=filtered,
        filter_reason="plausibility" if filtered else "",
    )


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestLookupPage(TestCase):
    """Filters, retired-list findability, permission gating."""

    @classmethod
    def setUpTestData(cls):
        cls.unit = qa_utils.create_unit(name="LUK: H200014")
        cls.retired = _series(cls.unit, "Retired Chamber Constancy", tier="monthly")
        cls.live = _series(cls.unit, "Live Daily Output")
        base = timezone.now() - datetime.timedelta(days=10)
        _point(cls.retired, base + datetime.timedelta(days=1), 100.0)
        _point(cls.retired, base + datetime.timedelta(days=5), 101.0)
        _point(cls.live, base + datetime.timedelta(days=1), 1.0)
        cls.user = User.objects.create_user("lukview", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )
        cls.nobody = User.objects.create_user("luknobody", "x@y.z", "pw")

    def setUp(self):
        self.client.force_login(self.user)

    def test_permission_gated(self):
        self.client.force_login(self.nobody)
        assert self.client.get(reverse("spc:lookup")).status_code == 403
        assert (
            self.client.get(
                reverse("spc:lookup-csv", kwargs={"pk": self.retired.pk})
            ).status_code
            == 403
        )

    def test_retired_list_series_findable(self):
        response = self.client.get(reverse("spc:lookup"))
        assert response.status_code == 200
        html = response.content.decode()
        assert "Retired Chamber Constancy" in html  # no dashboard hiding here
        assert "Live Daily Output" in html

    def test_name_filter(self):
        response = self.client.get(reverse("spc:lookup"), {"name": "Retired"})
        html = response.content.decode()
        assert "Retired Chamber Constancy" in html
        assert "Live Daily Output" not in html

    def test_period_filter_matches_last_reading(self):
        # a window that only contains the live series' single reading
        day = (timezone.now() - datetime.timedelta(days=9)).date().isoformat()
        response = self.client.get(reverse("spc:lookup"), {"from": day, "to": day})
        html = response.content.decode()
        assert "Live Daily Output" in html
        assert "Retired Chamber Constancy" not in html


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestLookupCsv(TestCase):
    """CSV export carries the readings in the requested range."""

    @classmethod
    def setUpTestData(cls):
        cls.unit = qa_utils.create_unit(name="LUK: H200015")
        cls.series = _series(cls.unit, "CSV Export Series")
        base = timezone.now() - datetime.timedelta(days=10)
        cls.p1 = _point(cls.series, base, 100.0)
        cls.p2 = _point(cls.series, base + datetime.timedelta(days=1), 101.0)
        cls.p_outside = _point(cls.series, base - datetime.timedelta(days=30), 99.0)
        cls.p_filtered = _point(
            cls.series, base + datetime.timedelta(days=2), 1e6, filtered=True
        )
        cls.user = User.objects.create_user("lukcsv", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )

    def setUp(self):
        self.client.force_login(self.user)

    def _csv(self, params=None):
        url = reverse("spc:lookup-csv", kwargs={"pk": self.series.pk})
        response = self.client.get(url, params or {})
        assert response.status_code == 200
        assert response["Content-Type"] == "text/csv"
        return response.content.decode()

    def test_full_history_export(self):
        content = self._csv()
        lines = content.strip().splitlines()
        assert len(lines) == 5  # header + 4 points
        assert "work_completed" in lines[0]
        assert "99.0" in content and "100.0" in content

    def test_date_range_export(self):
        day = (timezone.now() - datetime.timedelta(days=10)).date().isoformat()
        content = self._csv({"from": day, "to": day})
        lines = content.strip().splitlines()
        assert len(lines) == 2  # header + the one reading that day
        assert "100.0" in content
        assert "99.0" not in content

    def test_csv_columns_carry_signal_context(self):
        content = self._csv()
        assert "filtered" in content
        assert "plausibility" in content  # the filtered point's reason
