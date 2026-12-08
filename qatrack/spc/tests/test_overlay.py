"""Chart overlay tests (change spc-clinical-boards, task 2.8).

`series_chart_png` accepts a correlated second series (`overlay`) and
labelled threshold lines (`thresholds`) without changing the no-overlay
render; the view wires them from `?overlay=<pk>` / `?thresholds=1`. The
legacy trend_engine byte-identical guard is
test_overview.py::TestLegacyTrendEngineIsolation — it stays authoritative.
"""

import datetime

from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import charting, models


def _pointed_series(unit, name, base=100.0):
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier="daily",
    )
    start = timezone.now() - datetime.timedelta(days=20)
    for i in range(10):
        models.SpcPoint.objects.create(
            series=series,
            work_completed=start + datetime.timedelta(days=i),
            value_raw=base + i,
            value_clean=base + i,
        )
    return series


class TestSeriesChartPngOverlays:
    """Renderer-level overlay behaviour."""

    def test_overlay_and_thresholds_render(self, db):
        unit = qa_utils.create_unit(name="OVL: H200011")
        main = _pointed_series(unit, "Main Output")
        companion = _pointed_series(unit, "Companion Output", base=99.0)

        plain = charting.series_chart_png(main)
        overlaid = charting.series_chart_png(
            main,
            overlay={
                "rows": list(
                    companion.points.order_by("work_completed").values_list(
                        "work_completed", "value_clean"
                    )
                ),
                "label": companion.name,
            },
            thresholds=[
                {"label": "tolerance ↑ 106", "y": 106.0},
                {"label": "action ↑ 108", "y": 108.0, "color": "#d62728"},
            ],
        )
        assert len(plain) > 0 and len(overlaid) > 0
        assert overlaid != plain  # overlays change the render

    def test_empty_overlay_equals_plain(self, db):
        unit = qa_utils.create_unit(name="OVL: H200012")
        main = _pointed_series(unit, "Main Output")
        plain = charting.series_chart_png(main)
        empty = charting.series_chart_png(main, overlay={"rows": [], "label": "x"})
        assert empty == plain  # no overlay rows → byte-identical render


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestSeriesChartViewWiring(TestCase):
    """?overlay=<pk> and ?thresholds=1 wire into the render and template."""

    @classmethod
    def setUpTestData(cls):
        user, _ = User.objects.get_or_create(
            username="overlay_tests", defaults={"is_staff": True}
        )
        cls.unit = qa_utils.create_unit(name="OVL: H200013")
        cls.main = _pointed_series(cls.unit, "Main Output")
        cls.companion = _pointed_series(cls.unit, "Companion Output", base=99.0)
        # a UTI tolerance so ?thresholds=1 has lines to draw
        tol = qa_models.Tolerance.objects.create(
            type="absolute",
            act_low=90,
            tol_low=95,
            tol_high=105,
            act_high=110,
            created_by=user,
            modified_by=user,
        )
        uti = qa_models.UnitTestInfo.objects.create(
            unit=cls.unit, test=cls.main.test, tolerance=tol
        )
        cls.uti = uti
        cls.user = User.objects.create_user("ovlview", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )

    def setUp(self):
        self.client.force_login(self.user)

    def test_plain_render_has_controls(self):
        response = self.client.get(
            reverse("spc:series-chart", kwargs={"pk": self.main.pk})
        )
        assert response.status_code == 200
        html = response.content.decode()
        assert 'name="overlay"' in html
        assert "Companion Output" in html  # companion offered in the dropdown
        assert "myQA tolerance/action lines" in html

    def test_overlay_and_thresholds_render(self):
        url = reverse("spc:series-chart", kwargs={"pk": self.main.pk}) + (
            f"?overlay={self.companion.pk}&thresholds=1"
        )
        response = self.client.get(url)
        assert response.status_code == 200
        html = response.content.decode()
        assert "Companion Output" in html
        # the selected overlay stays selected; the checkbox stays checked
        assert 'value="%d" selected' % self.companion.pk in html
        assert "checked" in html

    def test_overlay_self_ignored(self):
        url = reverse("spc:series-chart", kwargs={"pk": self.main.pk}) + (
            f"?overlay={self.main.pk}"
        )
        response = self.client.get(url)
        assert response.status_code == 200
        assert response.context["overlay_series"] is None

    def test_thresholds_need_a_tolerance(self):
        self.uti.tolerance = None
        self.uti.save()
        url = reverse("spc:series-chart", kwargs={"pk": self.main.pk}) + "?thresholds=1"
        response = self.client.get(url)
        assert response.status_code == 200  # renders without lines
        self.uti.tolerance = qa_models.Tolerance.objects.first()
        self.uti.save()
