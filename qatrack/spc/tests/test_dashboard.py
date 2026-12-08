"""Equipment-class dashboard tests (landing cards, sentinel matrix, metric
tiers, hidden units, class table, review tabs, chart badge)."""

import datetime

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models, scope
from qatrack.spc.tests.test_review import _clear_surface_caches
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


def _machines(response, class_slug, group=0):
    """Machines by name for a class's landing-matrix group."""
    entry = {m["slug"]: m for m in response.context["matrices"]}[class_slug]
    return {m["name"]: m for m in entry["groups"][group]["machines"]}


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


def _clear_dashboard_cache():
    """Dashboard context is TTL-cached (task 2.13): tests start cold."""
    from django.core.cache import cache

    cache.delete("spc_dashboard_context")


class TestHiddenUnits(TestCase):
    def setUp(self):
        _clear_dashboard_cache()
        _clear_surface_caches()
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
        _clear_dashboard_cache()
        _clear_surface_caches()
        self.user = _viewer()
        self.client.force_login(self.user)

    def test_dashboard_cache_hit_and_fresh_bypass(self):
        """The assembled context is served from the shared cache (10 min
        TTL, count-validated); ?fresh=1 forces a rebuild (task 2.13)."""
        la = _typed_unit("LAC: H200100", "TrueBeam")
        _series(la, "cacheser", family="6mv_dose_output")
        first = self.client.get(reverse("spc:dashboard"))
        assert first.status_code == 200
        assert "LAC: H200100" in first.content.decode()  # board machine row
        # poison the cache with a marker context — served verbatim
        from django.core.cache import cache

        from qatrack.spc import models

        total = models.SpcSeries.objects.filter(enabled=True).count()
        marker = {"cards": [], "matrices": [], "boards": []}
        cache.set("spc_dashboard_context", (total, marker), 600)
        served = self.client.get(reverse("spc:dashboard"))
        assert "LAC: H200100" not in served.content.decode()
        forced = self.client.get(reverse("spc:dashboard") + "?fresh=1")
        assert "LAC: H200100" in forced.content.decode()  # forced rebuild
        again = self.client.get(reverse("spc:dashboard"))
        assert "LAC: H200100" in again.content.decode()  # re-cached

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

        groups = {m["slug"]: m for m in response.context["matrices"]}["treatment"][
            "groups"
        ]
        assert len(groups) == 1
        cols = [c["label"] for c in groups[0]["columns"]]
        assert cols == ["Output", "Flatness", "Symmetry", "Energy"]
        machines = _machines(response, "treatment")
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
        machines = _machines(response, "treatment")
        row = machines["LA524: H196713"]
        output = {c["label"]: c for c in row["cells"]}["Output"]
        assert output["status"] == "warn"  # worst across energies
        energies = {e["key"]: e for e in output["energies"]}
        assert set(energies) == {"6MV", "10MV", "10FFF"}
        assert energies["6MV"]["status"] == "ok"
        assert energies["10MV"]["status"] == "warn"
        assert energies["10FFF"]["status"] == "ok"
        # a clinical series carrying the energy field also resolves: 6x -> '6X'
        # (MPC-style beamoutputchange families are on the MPC board now)
        _ = _series(unit, "out6x", family="dose_output", energy="6x")
        response = self.client.get(reverse("spc:dashboard"))
        machines = _machines(response, "treatment")
        row = machines["LA524: H196713"]
        output = {c["label"]: c for c in row["cells"]}["Output"]
        keys = {e["key"] for e in output["energies"]}
        assert "6X" in keys

    def test_matrix_marks_never_measured_series_no_data(self):
        """Zero-point series (configured but never performed) read no_data,
        distinct from insufficient, and never mask a measured energy."""
        unit = _typed_unit("LA524: H196713", "TrueBeam")
        _series(unit, "out6", family="6mv_dose_output", forecast="ok")
        _series(unit, "out18", family="18mv_dose_output", n=0)

        response = self.client.get(reverse("spc:dashboard"))
        machines = _machines(response, "treatment")
        output = {c["label"]: c for c in machines["LA524: H196713"]["cells"]}["Output"]
        assert output["status"] == "ok"  # no_data ranks below ok
        energies = {e["key"]: e for e in output["energies"]}
        assert energies["6MV"]["status"] == "ok"
        assert energies["18MV"]["status"] == "no_data"

        quiet = _typed_unit("RFT26: H197686", "Treatment LINAC")
        _series(quiet, "out18", family="18mv_dose_output", n=0)
        response = self.client.get(reverse("spc:dashboard"))
        machines = _machines(response, "treatment")
        cells = {c["label"]: c for c in machines["RFT26: H197686"]["cells"]}
        assert cells["Output"]["status"] == "no_data"

    def test_simulation_matrix_splits_by_modality(self):
        """Simulation has CT columns and MRI columns — an MRI unit is not
        rated against HU sentinels it can never satisfy."""
        ct = _typed_unit("BCHC CT", "SOMATOM Definition AS")
        mri = _typed_unit("CPMCC MRI23 Magnetom Vida 3T", "Imaging Device")
        _series(ct, "hu1", family="1_centre_hu", forecast="ok")
        _series(ct, "couch", family="vertical_couch_movement_accuracy_0", forecast="ok")
        _series(
            mri,
            "freq",
            family="central_frequency_01_central_frequency_hz",
            forecast="ok",
        )
        _series(mri, "gain", family="transmit_gain_baseline", forecast="ok")

        response = self.client.get(reverse("spc:dashboard"))
        entry = {m["slug"]: m for m in response.context["matrices"]}["simulation"]
        assert [g["label"] for g in entry["groups"]] == ["CT", "MRI"]
        ct_group, mri_group = entry["groups"]
        assert [c["label"] for c in ct_group["columns"]] == [
            "HU constancy",
            "Noise",
            "Uniformity",
            "Geometry",
        ]
        assert [c["label"] for c in mri_group["columns"]] == [
            "Frequency",
            "Tx gain",
            "Ghosting/SNR",
        ]
        ct_machines = {m["name"]: m for m in ct_group["machines"]}
        mri_machines = {m["name"]: m for m in mri_group["machines"]}
        assert "CPMCC MRI23 Magnetom Vida 3T" not in ct_machines
        assert "BCHC CT" not in mri_machines
        cells_ct = {c["label"]: c for c in ct_machines["BCHC CT"]["cells"]}
        assert cells_ct["HU constancy"]["status"] == "ok"
        assert cells_ct["Geometry"]["status"] == "ok"
        cells_mri = {
            c["label"]: c for c in mri_machines["CPMCC MRI23 Magnetom Vida 3T"]["cells"]
        }
        assert cells_mri["Frequency"]["status"] == "ok"
        assert cells_mri["Tx gain"]["status"] == "ok"
        assert cells_mri["Ghosting/SNR"]["n"] == 0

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
        _clear_dashboard_cache()
        _clear_surface_caches()
        from django.contrib.auth.models import Group

        self.user = User.objects.create_user(username="tabphys", password="pw")
        group, _ = Group.objects.get_or_create(name="Physicist")
        self.user.groups.add(group)
        self.client.force_login(self.user)

    def _red(self, unit, name, family):
        """A series forecast-red AND clinically red (latest imported action
        verdict on a monthly-tier series) — the review table lists clinical
        states (task 2.9), which for monthly tiers come from the verdict."""
        series = _series(unit, name, family=family, tier="monthly")
        models.SpcForecast.objects.create(
            series=series, as_of=timezone.now(), state="red"
        )
        user, _ = User.objects.get_or_create(
            username="dashboard_tests", defaults={"is_staff": True}
        )
        uti = qa_models.UnitTestInfo.objects.create(unit=unit, test=series.test)
        tli = qa_utils.create_test_list_instance(work_completed=timezone.now())
        ti = qa_utils.create_test_instance(
            tli,
            unit_test_info=uti,
            value=1.0,
            work_completed=timezone.now(),
            status=qa_utils.create_status(),
        )
        ti.pass_fail = "action"
        ti.save(calculate_pass_fail=False)
        models.SpcPoint.objects.create(
            series=series,
            test_instance=ti,
            work_completed=timezone.now(),
            value_raw=1.0,
            value_clean=1.0,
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
