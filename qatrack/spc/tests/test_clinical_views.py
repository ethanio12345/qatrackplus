"""Clinical vocabulary rendering tests (change spc-clinical-boards, task 2.5).

The class table and dashboard show the MPPG 8.b vocabulary: clinical state,
source label (myQA / statistical), warning-range duration, trend glyph,
as-of date, flag count. Trend is a separate glyph/label and never the colour
communicating the clinical state.
"""

import datetime

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.scope import resolve_series_spec
from qatrack.spc.services.ingest import ensure_series


def _make_series(
    list_name,
    slug,
    test_name,
    unit,
    tier="daily",
):
    """A tracked clinical series on the given unit (treatment class)."""
    cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
    user, _ = User.objects.get_or_create(
        username="clinical_view_tests", defaults={"is_staff": True}
    )
    test = qa_models.Test.objects.create(
        name=test_name,
        slug=slug,
        type="simple",
        category=cat,
        created_by=user,
        modified_by=user,
    )
    test_list = qa_models.TestList.objects.filter(name=list_name).first()
    if test_list is None:
        test_list = qa_utils.create_test_list(name=list_name)
    if not qa_models.TestListMembership.objects.filter(
        test_list=test_list, test=test
    ).exists():
        qa_utils.create_test_list_membership(test_list, test)
    utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    series.tier = tier
    series.save(update_fields=["tier", "modified"])
    return utc, test, series


def _instance(utc, test, when, pass_fail="ok", skipped=False):
    uti, _ = qa_models.UnitTestInfo.objects.get_or_create(unit=utc.unit, test=test)
    tli = qa_utils.create_test_list_instance(
        unit_test_collection=utc, work_completed=when
    )
    ti = qa_utils.create_test_instance(
        tli,
        unit_test_info=uti,
        value=1.0,
        work_completed=when,
        status=qa_utils.create_status(),
    )
    ti.pass_fail = pass_fail
    ti.skipped = skipped
    ti.save(calculate_pass_fail=False)
    return ti


def _point(series, ti, when, breaches=False):
    point = models.SpcPoint.objects.create(
        series=series,
        test_instance=ti,
        work_completed=when,
        value_raw=1.0,
        value_clean=1.0,
    )
    if breaches:
        models.SpcSignal.objects.create(
            series=series,
            point=point,
            work_completed=when,
            rule_outcomes={"beyond_limits": True},
            status="action",
        )
    return point


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestClassTableVocabulary(TestCase):
    """The class table renders the clinical vocabulary columns."""

    @classmethod
    def setUpTestData(cls):
        tipe = qa_utils.create_unit_type(name="TrueBeam")
        cls.unit = qa_utils.create_unit(name="VOC: H200001", tipe=tipe)
        # monthly series: latest verdict = action (red, myQA source)
        cls.utc_m, cls.test_m, cls.monthly = _make_series(
            "2.Phys.Chamber.V1",
            "chamber_v1_output",
            "V1 Chamber Output",
            cls.unit,
            tier="monthly",
        )
        cls.ti_m = _instance(cls.utc_m, cls.test_m, timezone_now(), pass_fail="action")
        _point(cls.monthly, cls.ti_m, timezone_now())
        # daily series: two consecutive breaching sessions (statistical amber)
        cls.utc_d, cls.test_d, cls.daily = _make_series(
            "Daily Constancy Check V1",
            "kv_v1_dose_output",
            "V1 kV Dose Output",
            cls.unit,
            tier="daily",
        )
        base = timezone_now() - datetime.timedelta(days=1)
        for offset in (0, 1):
            ti = _instance(
                cls.utc_d, cls.test_d, base + datetime.timedelta(days=offset)
            )
            _point(cls.daily, ti, base + datetime.timedelta(days=offset), breaches=True)
        # not-applicable series: zero-width band on the UTI
        cls.utc_z, cls.test_z, cls.zero = _make_series(
            "Daily Constancy Check V2",
            "kv_v2_dose_output",
            "V2 kV Dose Output",
            cls.unit,
            tier="daily",
        )
        ti_z = _instance(cls.utc_z, cls.test_z, timezone_now())
        _point(cls.zero, ti_z, timezone_now())
        user, _ = User.objects.get_or_create(
            username="clinical_view_tests", defaults={"is_staff": True}
        )
        tol = qa_models.Tolerance.objects.create(
            type="absolute",
            act_low=0,
            tol_low=0,
            tol_high=0,
            act_high=0,
            created_by=user,
            modified_by=user,
        )
        uti_z = qa_models.UnitTestInfo.objects.get(unit=cls.utc_z.unit, test=cls.test_z)
        uti_z.tolerance = tol
        uti_z.save()

        cls.user = User.objects.create_user("vocview", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )

    def setUp(self):
        cache.delete("spc_lane_series_pks:clinical")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.delete("spc_lane_series_pks:clinical")

    def _html(self):
        response = self.client.get(reverse("spc:overview"))
        assert response.status_code == 200
        return response.content.decode()

    def test_monthly_red_from_myqa_verdict(self):
        html = self._html()
        assert "V1 Chamber Output" in html
        # the red row carries the myQA source label and the breach date
        row = _row_for(html, "V1 Chamber Output")
        assert ">red</span>" in row
        assert "myQA" in row
        # the template renders in the site timezone (America/Toronto): compare
        # with localtime, not UTC — a raw UTC date fails 00:00-04:00 UTC
        from django.utils import timezone

        assert timezone.localdate(timezone_now()).strftime("%Y-%m-%d") in row

    def test_daily_statistical_amber_labelled(self):
        row = _row_for(self._html(), "V1 kV Dose Output")
        assert ">amber</span>" in row
        assert "statistical" in row  # source label, not red
        assert ">red</span>" not in row

    def test_not_applicable_row(self):
        row = _row_for(self._html(), "V2 kV Dose Output")
        assert ">n/a</span>" in row

    def test_trend_glyph_separate_from_clinical_state(self):
        html = self._html()
        assert "▲" in html or "△" in html or "○" in html
        # header vocabulary present
        for header in ("Clinical", "Source", "In range", "Trend", "As of", "Flags 90d"):
            assert header in html


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestDashboardClinicalBoard(TestCase):
    """The dashboard cards carry clinical counts; a machine-level clinical
    board table lists the worst series' evidence per machine."""

    @classmethod
    def setUpTestData(cls):
        tipe = qa_utils.create_unit_type(name="TrueBeam")
        cls.unit = qa_utils.create_unit(name="VOC: H200002", tipe=tipe)
        cls.utc, cls.test, cls.monthly = _make_series(
            "2.Phys.Chamber.V2",
            "chamber_v2_output",
            "V2 Chamber Output",
            cls.unit,
            tier="monthly",
        )
        ti = _instance(cls.utc, cls.test, timezone_now(), pass_fail="tolerance")
        _point(cls.monthly, ti, timezone_now())
        cls.user = User.objects.create_user("vocboard", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )

    def setUp(self):
        cache.delete("spc_lane_series_pks:clinical")
        cache.delete("spc_lane_series_pks:mpc")
        cache.delete("spc_dashboard_context")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.delete("spc_lane_series_pks:clinical")
        cache.delete("spc_lane_series_pks:mpc")
        cache.delete("spc_dashboard_context")

    def test_board_row_and_card_counts(self):
        response = self.client.get(reverse("spc:dashboard"))
        assert response.status_code == 200
        html = response.content.decode()
        assert "clinical state by machine" in html
        assert self.unit.name in html
        row = _row_for(html, self.unit.name)
        assert ">amber</span>" in row  # tolerance verdict → amber
        assert "myQA" in row
        assert "1 session" in row  # warning-range duration
        assert "red = beyond the myQA action limit" in html  # vocabulary legend


def timezone_now():
    from django.utils import timezone

    return timezone.now()


def _row_for(html, name):
    """The <tr> containing the named series/machine."""
    for chunk in html.split("<tr"):
        if name in chunk:
            return chunk
    raise AssertionError(f"no row for {name!r}")
