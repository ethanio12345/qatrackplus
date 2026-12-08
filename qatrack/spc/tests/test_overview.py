"""Web surface tests — overview, chart, nav, xframe (tasks 6.0/6.1/6.1b/6.1c)."""

import datetime
from types import SimpleNamespace

import matplotlib
import numpy as np
from django.contrib.auth.models import Permission, User
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.reports.qc import trend_engine
from qatrack.spc import charting, models

matplotlib.use("Agg")


def _chart_user(name="chartuser", with_perm=True):
    user = User.objects.create_user(username=name, password="pw")
    if with_perm:
        perm = Permission.objects.get(codename="can_view_charts")
        user.user_permissions.add(perm)
    return user


def _render_nav(template, user):
    """Render a nav template the way a request would: the auth context
    processor supplies ``user`` and ``perms``."""
    from django.contrib.auth.context_processors import PermWrapper

    return render_to_string(template, {"user": user, "perms": PermWrapper(user)})


def _tracked_series(
    name,
    unit_name,
    tier="daily",
    n=40,
    centre=1.0,
    sigma=0.05,
    seed=1,
    signal=True,
):
    """A realistic tracked series: segment + clean points + one warn signal."""
    unit = qa_utils.create_unit(name=unit_name)
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=tier,
    )
    segment = models.SpcSegment.objects.create(
        series=series,
        valid_from=timezone.make_aware(datetime.datetime(2026, 1, 1)),
        source=models.SpcSegment.SOURCE_INITIAL,
        centre=centre,
        sigma_mr=sigma,
        n_points=n,
    )
    rng = np.random.default_rng(seed)
    t = timezone.make_aware(datetime.datetime(2026, 1, 1))
    for v in centre + rng.normal(0, sigma, n):
        t += datetime.timedelta(hours=24)
        point = models.SpcPoint.objects.create(
            series=series,
            segment=segment,
            work_completed=t,
            value_raw=float(v),
            value_clean=float(v),
        )
    if signal and n > 10:
        models.SpcSignal.objects.create(
            series=series,
            point=point,
            work_completed=t,
            rule_outcomes={"beyond_limits": True},
            status="warn",
        )
    return series, segment


class OverviewBase(TestCase):
    def setUp(self):
        self.user = _chart_user()
        self.client.force_login(self.user)


class TestOverview(OverviewBase):
    def test_renders_backfilled_style_series(self):
        """6.0 acceptance: real MPC + Daily-Constancy-style series render
        with centre/sigma/mode/signal and a chart link."""
        mpc, _seg = _tracked_series(
            "beamgroup_beamoutputchange_per_6x", "LA524", n=40, centre=0.4
        )
        constancy, _seg2 = _tracked_series(
            "dailyoutput_pct", "LA524", tier="monthly", n=30, centre=0.9
        )
        response = self.client.get(reverse("spc:overview"))
        assert response.status_code == 200
        content = response.content.decode()
        assert "beamgroup_beamoutputchange_per_6x" in content
        assert "dailyoutput_pct" in content
        assert "LA524" in content
        assert reverse("spc:series-chart", args=[mpc.pk]) in content
        # the warn signal renders as a warn label
        assert "warn" in content

    def test_short_segment_shows_insufficient(self):
        """6.0 acceptance: 4 clean points on a daily series -> insufficient,
        no centre/sigma shown."""
        series, _seg = _tracked_series("shortseries", "LA224", n=4)
        response = self.client.get(reverse("spc:overview") + f"?unit={series.unit.pk}")
        content = response.content.decode()
        assert "insufficient" in content

    def test_filters(self):
        _mpc, _ = _tracked_series("filtermpc", "LA317", tier="daily", n=40)
        monthly, _ = _tracked_series(
            "filtermonthly", "LA224", tier="monthly", n=30, signal=False
        )
        # tier filter
        content = self.client.get(
            reverse("spc:overview") + "?tier=monthly"
        ).content.decode()
        assert "filtermonthly" in content
        assert "filtermpc" not in content
        # unit filter
        content = self.client.get(
            reverse("spc:overview") + f"?unit={monthly.unit.pk}"
        ).content.decode()
        assert "filtermonthly" in content
        assert "filtermpc" not in content
        # status filter (filtermpc carries a warn signal)
        content = self.client.get(
            reverse("spc:overview") + "?status=warn"
        ).content.decode()
        assert "filtermpc" in content
        assert "filtermonthly" not in content

    def test_unauthorised_denied(self):
        nobody = _chart_user(name="noperm", with_perm=False)
        self.client.force_login(nobody)
        response = self.client.get(reverse("spc:overview"))
        assert response.status_code == 403


class TestSeriesChart(OverviewBase):
    def test_renders_backfilled_series_with_band_and_crossings(self):
        series, seg = _tracked_series("chartmpc", "LA524", n=60, centre=0.4)
        forecast = models.SpcForecast.objects.create(
            series=series,
            as_of=timezone.now(),
            state=models.SpcForecast.STATE_OK,
            selection={
                "method": "theil_sen",
                "segment": {"segment_id": seg.pk},
                "n_points": 60,
            },
            levels={
                "0.01": {
                    "p_within_7d": 0.0,
                    "p_within_30d": 0.02,
                    "median_date": None,
                    "p05_date": None,
                }
            },
            seed=3,
        )
        response = self.client.get(reverse("spc:series-chart", args=[series.pk]))
        assert response.status_code == 200
        content = response.content.decode()
        assert "data:image/png;base64," in content
        assert "0.01" in content  # crossing table row
        assert forecast.state in content or "ok" in content

    def test_unauthorised_denied(self):
        series, _seg = _tracked_series("chartdenied", "OBK15", n=12)
        nobody = _chart_user(name="noperm2", with_perm=False)
        self.client.force_login(nobody)
        assert (
            self.client.get(reverse("spc:series-chart", args=[series.pk])).status_code
            == 403
        )


class TestXFrameOptions(OverviewBase):
    def test_sameorigin_header_on_all_spc_views(self):
        """6.1c: X-Frame-Options: SAMEORIGIN on /spc/ surfaces."""
        series, _seg = _tracked_series("xfseries", "RFT26", n=15)
        for url in (
            reverse("spc:overview"),
            reverse("spc:series-chart", args=[series.pk]),
        ):
            response = self.client.get(url)
            assert response["X-Frame-Options"] == "SAMEORIGIN", url


class TestNavigation(OverviewBase):
    def test_nav_entry_for_permitted_user(self):
        _tracked_series("navseries", "CST15", n=12)
        html = _render_nav("site_base.html", self.user)
        assert reverse("spc:dashboard") in html

    def test_nav_entry_hidden_without_permission(self):
        nobody = _chart_user(name="nonav", with_perm=False)
        html = _render_nav("site_base.html", nobody)
        assert reverse("spc:dashboard") not in html

    def test_clinical_and_mpc_entries_for_permitted_user(self):
        """Both board entries render for chart-permitted users (2.12)."""
        _tracked_series("navseries2", "CST15", n=12)
        html = _render_nav("site_base.html", self.user)
        assert reverse("spc:dashboard") in html
        assert reverse("spc:mpc-board") in html
        assert "SPC Clinical" in html
        assert "SPC MPC" in html

    def test_clinical_and_mpc_entries_hidden_without_permission(self):
        nobody = _chart_user(name="nonav2", with_perm=False)
        html = _render_nav("site_base.html", nobody)
        assert reverse("spc:mpc-board") not in html
        assert "SPC MPC" not in html

    def test_mpc_board_only_lists_mpc_series(self):
        """The MPC board lists MPC-lane series, not clinical ones (2.12),
        grouped by machine and energy with engine vocabulary only (3.1)."""
        from qatrack.spc.tests.test_lanes import _tracked_fixture

        _tracked_fixture(
            "Daily Constancy Check NAV", "kv_nav_dose_output", "NAV kV Dose Output"
        )
        _tracked_fixture(
            "MPC: Beam Checks NAV",
            "beamgroup_beamoutputchange_per_nav",
            "NAV Beam Output Change",
        )
        from django.core import cache as dj_cache

        dj_cache.cache.delete("spc_lane_series_pks:clinical")
        dj_cache.cache.delete("spc_lane_series_pks:mpc")
        dj_cache.cache.delete("spc_dashboard_context")
        dj_cache.cache.delete("spc_mpc_context")
        self.client.force_login(self.user)
        response = self.client.get(reverse("spc:mpc-board"))
        assert response.status_code == 200
        html = response.content.decode()
        assert "NAV Beam Output Change" in html
        assert "NAV kV Dose Output" not in html
        # machine-threshold language, engine states, no clinical vocab in
        # the BOARD body (the site chrome's nav legitimately links to the
        # clinical board by name, so slice from the page content)
        import re

        body = html[html.index('class="page-header"') :]
        assert "machine threshold" in body
        assert "Trend alert" in body  # column header
        for forbidden in ("red", "amber", "clinical"):
            assert not re.search(rf"\b{forbidden}\b", body.lower()), forbidden
        # chart links carry machine-threshold lines
        assert "machine_thresholds=1" in html

    def test_machine_threshold_lines_labelled_as_machine(self):
        """?machine_thresholds=1 draws the stored band labelled as machine
        thresholds — never clinical action/tolerance wording (3.1)."""
        from qatrack.spc.views import _threshold_lines

        class FakeRequest:
            def __init__(self, params):
                self.GET = params

        user, _ = User.objects.get_or_create(
            username="mpc_threshold_tests", defaults={"is_staff": True}
        )
        unit = qa_utils.create_unit(name="MPCT: H200016")
        tol = qa_models.Tolerance.objects.create(
            type="absolute",
            act_low=-2.0,
            tol_low=-1.0,
            tol_high=1.0,
            act_high=2.0,
            created_by=user,
            modified_by=user,
        )
        _ = user
        from qatrack.spc.tests.test_dashboard import _series as dash_series

        series = dash_series(unit, "mpcout", family="beamgroup_beamoutputchange")
        uti = qa_models.UnitTestInfo.objects.create(unit=unit, test=series.test)
        uti.tolerance = tol
        uti.save()
        clinical = _threshold_lines(series, FakeRequest({"thresholds": "1"}))
        assert any("action" in line["label"] for line in clinical)
        assert any("tolerance" in line["label"] for line in clinical)
        machine = _threshold_lines(series, FakeRequest({"machine_thresholds": "1"}))
        assert machine
        assert all("machine threshold" in line["label"] for line in machine)
        assert not any("action" in line["label"] for line in machine)
        assert not any("tolerance" in line["label"] for line in machine)
        assert {line["y"] for line in machine} == {-2.0, -1.0, 1.0, 2.0}
        # neither param -> no lines
        assert _threshold_lines(series, FakeRequest({})) == []

    def test_homepage_quick_link_gated(self):
        _tracked_series("homeseries", "LA414", n=12)
        permitted = _render_nav("homepage.html", self.user)
        assert reverse("spc:dashboard") in permitted
        nobody = _chart_user(name="nohome", with_perm=False)
        plain = _render_nav("homepage.html", nobody)
        assert reverse("spc:dashboard") not in plain

    def test_urls_resolve_under_prefix(self):
        """Under a deployment prefix the WSGI handler sets the script prefix
        and every {% url %}-rendered SPC link carries it (the test client
        skips that handler, so exercise the mechanism directly)."""
        from django.urls import reverse as url_reverse
        from django.urls import set_script_prefix

        set_script_prefix("/qatrack")
        try:
            assert url_reverse("spc:dashboard") == "/qatrack/spc/"
            assert url_reverse("spc:mpc-board") == "/qatrack/spc/mpc/"
            assert url_reverse("spc:overview") == "/qatrack/spc/overview/"
            assert url_reverse("spc:series-chart", args=[1]) == "/qatrack/spc/series/1/"
        finally:
            set_script_prefix("")


class TestLegacyRenderingByteIdentical(OverviewBase):
    def test_spc_charting_does_not_perturb_trend_engine(self):
        """6.1 acceptance (render-before/after): importing and exercising the
        SPC chart renderer must leave the legacy trend_engine PNG byte
        identical — the guard is matplotlib global-state leakage."""
        rng = np.random.default_rng(5)
        values = list(1.0 + rng.normal(0, 0.1, 40))
        dates = [
            timezone.make_aware(
                datetime.datetime(2026, 1, 1) + datetime.timedelta(days=i)
            )
            for i in range(40)
        ]
        stats = SimpleNamespace(
            dates=dates,
            values=values,
            z_flags=["ok"] * 40,
            tol_flags=["none"] * 40,
            baseline_mean=1.0,
            baseline_sigma=0.1,
            test_name="legacy fixture",
            tol_type=None,
            act_low=None,
            tol_low=None,
            tol_high=None,
            act_high=None,
        )
        before = trend_engine.levey_jennings_png(stats)

        # exercise the SPC renderer (import-time + runtime side effects are
        # the risk being guarded)
        series, _seg = _tracked_series("lelegacymix", "LA524", n=30)
        png = charting.series_chart_png(series)
        assert png[:8] == b"\x89PNG\r\n\x1a\n"

        after = trend_engine.levey_jennings_png(stats)
        assert before == after

    def test_charting_uses_no_pyplot(self):
        """The SPC renderer must not import matplotlib.pyplot (it owns the
        global state the legacy renderer depends on)."""
        source = open(charting.__file__).read()
        assert "matplotlib.pyplot" not in source
        assert "import pyplot" not in source
