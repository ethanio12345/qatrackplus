"""Equipment-class dashboard tests (landing cards, sentinel matrix, metric
tiers, hidden units, class table, review tabs, chart badge)."""

import datetime

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models, scope
from qatrack.units.models import UnitType

FIXTURES = "fixtures/"  # noqa: F401 — silence accidental import removals


def _viewer(name="dashuser"):
    user = User.objects.create_user(username=name, password="pw")
    user.user_permissions.add(Permission.objects.get(codename="can_view_charts"))
    return user


def _typed_unit(name, type_name, active=True):
    tipe, _ = UnitType.objects.get_or_create(name=type_name)
    unit = qa_utils.create_unit(name=name, tipe=tipe)
    if not active:
        unit.active = False
        unit.save()
    return unit


def _series(
    unit,
    name,
    family="",
    tier="daily",
    n=30,
    centre=1.0,
    signal=False,
    forecast=None,
    energy="",
):
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=tier,
        metric_family=family,
        energy=energy,
    )
    segment = models.SpcSegment.objects.create(
        series=series,
        valid_from=timezone.make_aware(datetime.datetime(2026, 1, 1)),
        source=models.SpcSegment.SOURCE_INITIAL,
        centre=centre,
        sigma_mr=0.05,
        n_points=n,
    )
    t = timezone.make_aware(datetime.datetime(2026, 1, 1))
    last = None
    for _ in range(n):
        t += datetime.timedelta(hours=24)
        last = models.SpcPoint.objects.create(
            series=series,
            segment=segment,
            work_completed=t,
            value_raw=centre,
            value_clean=centre,
        )
    if signal:
        models.SpcSignal.objects.create(
            series=series,
            point=last,
            work_completed=last.work_completed,
            rule_outcomes={},
            status="warn",
        )
    if forecast:
        models.SpcForecast.objects.create(
            series=series, as_of=timezone.now(), state=forecast
        )
    return series


class TestConfig(TestCase):
    def test_classes_and_hidden_load(self):
        config = scope.load_dashboard_config()
        slugs = [c.slug for c in config.classes]
        assert slugs == ["treatment", "simulation", "dosimetry"]
        assert config.hidden == ["LA414", "LA512", "TestLinac", "test"]

    def test_class_mapping(self):
        assert scope.dashboard_class_for("TrueBeam") == "treatment"
        assert scope.dashboard_class_for("Treatment LINAC") == "treatment"
        assert scope.dashboard_class_for("Xstrahl") == "treatment"
        assert scope.dashboard_class_for("SOMATOM Definition AS") == "simulation"
        assert scope.dashboard_class_for("Imaging Device") == "simulation"
        assert scope.dashboard_class_for("Farmer") == "dosimetry"
        assert scope.dashboard_class_for("Something else") is None


class TestMetricTier(TestCase):
    def test_primary_sentinels(self):
        for family in (
            "6mv_dose_output",
            "10fff_dose_output",
            "filter_9_300kv_dose_output",  # DXR kV filters
            "beamgroup_beamoutputchange",
            "output",
            "10mv_flatness_inline",
            "6mev_flatness",
            "beamgroup_beamuniformitychange",
            "6mv_symmetry_crossline",
            "9mev_symmetry_inline",
            "18mv_energy_factor",
            "hu_trends_120kv_09_ldpe",  # CT
            "8_noise_si",  # CT noise
            "sr_90_constancy_04_avg_reading_nc",  # chambers
            "pre_irradiation_leakage_leakage_current_pa",
        ):
            assert scope.metric_tier(family) == "primary", family

    def test_geometric(self):
        for family in (
            "beamgroup_beamcentershift_mm",
            "6fff_center_inline",
            "isocentergroup_isocentermvoffset_mm",
            "kv_radiation_isocentricity_winston_lutz_deviation_3d",
            "collimationgroup_mlcgroup_mlcmeanoffseta_mm",  # bank level
            "collimationgroup_jawsgroup_jawx1_mm",
            "static_picket_fence_standard_deviation",
            "couchgroup_couchlat_mm",
            "siemens_direct_laser_check_03_z",
            "geometric_distortion",
        ):
            assert scope.metric_tier(family) == "geometric", family

    def test_secondary(self):
        for family in (
            # per-leaf detail stays secondary even though bank MLC is geometric
            "collimationdevicesgroup_mlcgroup_mlcposition1_mlcleavesa_mlcleaf35_mm",
            "wedge_constancy",
            "standard_plan_constancy_gynae_6mv_06_lateral_shift",
            "10mv_penumbra_left_inline",
            "6mv_field_width_inline",
            "normalization_value",
        ):
            assert scope.metric_tier(family) == "secondary", family


class TestHiddenUnits(TestCase):
    def setUp(self):
        self.user = _viewer()
        self.client.force_login(self.user)

    def test_hidden_units_excluded_from_overview(self):
        visible, _ = _series_ok("LA317: 2972", family="6mv_dose_output")
        _hidden, _ = _series_ok("LA414: H191733", family="6mv_dose_output")
        _fixture, _ = _series_ok("TestLinac", family="output")
        content = self.client.get(reverse("spc:overview")).content.decode()
        assert "LA317: 2972" in content
        assert "LA414: H191733" not in content
        assert "TestLinac" not in content
        _ = visible

    def test_hidden_units_excluded_from_landing_counts(self):
        _series_ok("LA512: H191182", family="6mv_dose_output")
        response = self.client.get(reverse("spc:dashboard"))
        cards = {c["slug"]: c for c in response.context["cards"]}
        assert cards["treatment"]["n_series"] == 0


def _series_ok(unit_name, family):
    unit = _typed_unit(unit_name, "TrueBeam")
    return unit, _series(unit, family.split("_")[0] + "test", family=family)


class TestLandingDashboard(TestCase):
    def setUp(self):
        self.user = _viewer()
        self.client.force_login(self.user)

    def test_cards_and_matrix(self):
        la317 = _typed_unit("LA317: 2972", "TrueBeam")
        la224 = _typed_unit("LA224: H196406", "TrueBeam")
        _series(la317, "out", family="6mv_dose_output", forecast="ok")
        _series(la317, "flat", family="6mv_flatness")
        _series(la224, "sym", family="6mv_symmetry_crossline", signal=True)
        _series(la224, "nrg", family="6mv_energy_factor", forecast="amber")
        # not treatment: never in the matrix
        chamber = _typed_unit("PTW Farmer: 8451", "Farmer")
        _series(chamber, "ch", family="output")

        response = self.client.get(reverse("spc:dashboard"))
        assert response.status_code == 200
        cards = {c["slug"]: c for c in response.context["cards"]}
        assert cards["treatment"]["n_series"] == 4
        assert cards["dosimetry"]["n_series"] == 1  # the Farmer output series
        assert cards["treatment"]["red_amber"] == 1

        cols = [c["label"] for c in response.context["matrix_cols"]]
        assert cols == ["Output", "Flatness", "Symmetry", "Energy"]
        machines = {m["name"]: m for m in response.context["matrix_machines"]}
        assert "PTW Farmer: 8451" not in machines
        la224_row = machines["LA224: H196406"]
        cells = {c["label"]: c for c in la224_row["cells"]}
        assert cells["Symmetry"]["status"] == "warn"
        assert cells["Energy"]["red_amber"] is True
        assert cells["Output"]["n"] == 0
        la317_row = machines["LA317: 2972"]
        cells317 = {c["label"]: c for c in la317_row["cells"]}
        assert cells317["Output"]["status"] == "ok"

    def test_matrix_breaks_down_by_energy(self):
        """Each sentinel cell expands to per-energy statuses: one energy at
        warn must not mask a sibling at ok."""
        unit = _typed_unit("LA524: H196713", "TrueBeam")
        _series(unit, "out6", family="6mv_dose_output", forecast="ok")
        _series(unit, "out10", family="10mv_dose_output", signal=True)
        _series(unit, "flat6", family="6mv_flatness")
        _series(unit, "fff10", family="10fff_dose_output")

        response = self.client.get(reverse("spc:dashboard"))
        machines = {m["name"]: m for m in response.context["matrix_machines"]}
        row = machines["LA524: H196713"]
        output = {c["label"]: c for c in row["cells"]}["Output"]
        assert output["status"] == "warn"  # worst across energies
        energies = {e["key"]: e for e in output["energies"]}
        assert set(energies) == {"6MV", "10MV", "10FFF"}
        assert energies["6MV"]["status"] == "ok"
        assert energies["10MV"]["status"] == "warn"
        assert energies["10FFF"]["status"] == "ok"
        # energy field (MPC-style) also resolves: 6x -> '6X'
        mpc = _series(unit, "mpcout", family="beamgroup_beamoutputchange", energy="6x")
        _ = mpc
        response = self.client.get(reverse("spc:dashboard"))
        machines = {m["name"]: m for m in response.context["matrix_machines"]}
        row = machines["LA524: H196713"]
        output = {c["label"]: c for c in row["cells"]}["Output"]
        keys = {e["key"] for e in output["energies"]}
        assert "6X" in keys

    def test_unauthorised_denied(self):
        nobody = User.objects.create_user(username="dashno", password="pw")
        self.client.force_login(nobody)
        assert self.client.get(reverse("spc:dashboard")).status_code == 403

    def test_xframe_header(self):
        assert (
            self.client.get(reverse("spc:dashboard"))["X-Frame-Options"] == "SAMEORIGIN"
        )


class TestClassTable(TestCase):
    def setUp(self):
        self.user = _viewer()
        self.client.force_login(self.user)
        self.la317 = _typed_unit("LA317: 2972", "TrueBeam")
        self.chamber = _typed_unit("PTW Farmer: 8451", "Farmer")
        _series(self.la317, "out1", family="6mv_dose_output")
        _series(self.la317, "jaw1", family="collimationgroup_jawsgroup_jawx1_mm")
        _series(self.la317, "pen1", family="6mv_penumbra_left_inline")
        _series(self.chamber, "sr90", family="sr_90_constancy_04_avg_reading_nc")

    def test_class_scoping(self):
        content = self.client.get(
            reverse("spc:class-table", args=["treatment"])
        ).content.decode()
        assert "out1" in content and "jaw1" in content
        assert "sr90" not in content
        assert "PTW Farmer: 8451" not in content

    def test_tier_groups(self):
        primary = self.client.get(
            reverse("spc:class-table", args=["treatment"]) + "?group=primary"
        ).content.decode()
        assert "out1" in primary and "pen1" not in primary and "jaw1" not in primary
        geometric = self.client.get(
            reverse("spc:class-table", args=["treatment"]) + "?group=geometric"
        ).content.decode()
        assert "jaw1" in geometric and "out1" not in geometric
        secondary = self.client.get(
            reverse("spc:class-table", args=["treatment"]) + "?group=secondary"
        ).content.decode()
        assert "pen1" in secondary and "out1" not in secondary

    def test_all_classes_via_overview(self):
        content = self.client.get(reverse("spc:overview")).content.decode()
        assert "out1" in content and "sr90" in content

    def test_unknown_class_404(self):
        assert (
            self.client.get(reverse("spc:class-table", args=["nope"])).status_code
            == 404
        )


class TestReviewTabs(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.user = User.objects.create_user(username="tabphys", password="pw")
        group, _ = Group.objects.get_or_create(name="Physicist")
        self.user.groups.add(group)
        self.client.force_login(self.user)

    def _red(self, unit, name, family):
        series = _series(unit, name, family=family)
        models.SpcForecast.objects.create(
            series=series, as_of=timezone.now(), state="red"
        )
        return series

    def test_default_all_and_class_tabs(self):
        la = _typed_unit("LA524: H196713", "TrueBeam")
        ct = _typed_unit("BCHC CT", "SOMATOM Definition AS")
        self._red(la, "laout", "6mv_dose_output")
        self._red(ct, "cthu", "hu_trends_120kv_09_ldpe")
        content = self.client.get(reverse("spc:review")).content.decode()
        assert "laout" in content and "cthu" in content
        response = self.client.get(reverse("spc:review-class", args=["treatment"]))
        content = response.content.decode()
        assert "laout" in content and "cthu" not in content
        response = self.client.get(reverse("spc:review-class", args=["simulation"]))
        content = response.content.decode()
        assert "cthu" in content and "laout" not in content

    def test_dismiss_redirect_preserves_class(self):
        la = _typed_unit("LA524: H196713", "TrueBeam")
        series = _series(la, "candout", family="6mv_dose_output")
        _ = series
        event = models.SpcEvent.objects.create(
            unit=la,
            date=timezone.localdate(),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        response = self.client.post(
            reverse("spc:review-class", args=["treatment"]),
            {"action": "dismiss", "pks": [event.pk]},
        )
        assert response.status_code == 302
        assert reverse("spc:review-class", args=["treatment"]) in response["Location"]


class TestChartBadge(TestCase):
    def setUp(self):
        self.user = _viewer()
        self.client.force_login(self.user)

    def test_primary_series_shows_tier_badge(self):
        unit = _typed_unit("LA524: H196713", "TrueBeam")
        series = _series(unit, "badgeout", family="6mv_dose_output")
        content = self.client.get(
            reverse("spc:series-chart", args=[series.pk])
        ).content.decode()
        assert "primary" in content

    def test_secondary_series_shows_tier_badge(self):
        unit = _typed_unit("LA524: H196713", "TrueBeam")
        series = _series(unit, "badgeleaf", family="6mv_penumbra_left_inline")
        content = self.client.get(
            reverse("spc:series-chart", args=[series.pk])
        ).content.decode()
        assert "secondary" in content
