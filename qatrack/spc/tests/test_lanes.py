"""Lane configuration tests (change spc-clinical-boards, task 2.1, design D1).

``dashboard.lanes`` in scope.yaml maps scope areas to the clinical or MPC
lane. Presentation only: the mapping decides where a series is listed, not
what the engine tracks.
"""

from qatrack.spc import models as spc_models
from qatrack.spc.scope import (
    areas_for_lane,
    lane_for_area,
    load_dashboard_config,
    resolve_series_spec,
)


def test_mpc_areas_map_to_mpc_lane():
    assert lane_for_area("mpc") == "mpc"
    assert lane_for_area("mpc_leaf") == "mpc"


def test_clinical_areas_map_to_clinical_lane():
    for area in (
        "daily_constancy",
        "exacTrac",
        "ct",
        "mri",
        "chamber",
        "monthly_linac",
    ):
        assert lane_for_area(area) == "clinical", area


def test_unknown_area_resolves_safely_to_clinical():
    assert lane_for_area("not_a_real_area") == "clinical"
    assert lane_for_area("") == "clinical"
    assert lane_for_area(None) == "clinical"


def test_areas_for_lane_partition():
    mpc = areas_for_lane("mpc")
    clinical = areas_for_lane("clinical")
    assert "mpc" in mpc and "mpc_leaf" in mpc
    assert "daily_constancy" in clinical and "monthly_linac" in clinical
    assert not set(mpc) & set(clinical)


def test_lanes_loaded_into_dashboard_config():
    lanes = load_dashboard_config().lanes
    assert lanes.get("mpc") == "mpc"
    assert lanes.get("monthly_linac") == "clinical"


def test_amber_rule_record_served():
    """The recorded dashboard.amber_rule (fresh D3 measurement) is served
    with its measured rate and date."""
    from qatrack.spc import scope

    record = scope.amber_rule()
    assert record["rule"] == "limits_cusum_x2"
    assert record["consecutive"] == 2
    assert record["measured_on"] == "2026-12-08"
    assert record["measured_mean_pct"] == 0.69
    assert record["measured_populated_worst_pct"] == 2.44


def test_amber_rule_defaults_without_record(tmp_path):
    """A scope config without the record serves the module default."""
    from qatrack.spc import scope

    yaml_file = tmp_path / "scope.yaml"
    yaml_file.write_text("dashboard:\n  classes: {}\n")
    record = scope.amber_rule(config=scope.load_dashboard_config(path=yaml_file))
    assert record["rule"] == "limits_cusum_x2"
    assert record["consecutive"] == 2


def test_amber_rule_consecutive_from_rule_name(tmp_path):
    """``limits_cusum_xN`` records derive ``consecutive`` from the name."""
    from qatrack.spc import scope

    yaml_file = tmp_path / "scope.yaml"
    yaml_file.write_text("dashboard:\n  amber_rule:\n    rule: limits_cusum_x3\n")
    record = scope.amber_rule(config=scope.load_dashboard_config(path=yaml_file))
    assert record["rule"] == "limits_cusum_x3"
    assert record["consecutive"] == 3


def test_amber_rule_any_signal(tmp_path):
    from qatrack.spc import scope

    yaml_file = tmp_path / "scope.yaml"
    yaml_file.write_text("dashboard:\n  amber_rule:\n    rule: any_signal\n")
    record = scope.amber_rule(config=scope.load_dashboard_config(path=yaml_file))
    assert record["rule"] == "any_signal"
    assert record["consecutive"] == 1


# --------------------------------------------------------------- view tests

from django.contrib.auth.models import Permission, User  # noqa: E402
from django.core.cache import cache  # noqa: E402
from django.test import TestCase, override_settings  # noqa: E402
from django.urls import reverse  # noqa: E402

from qatrack.qa import models as qa_models  # noqa: E402
from qatrack.qa.tests import utils as qa_utils  # noqa: E402
from qatrack.spc.services.ingest import ensure_series  # noqa: E402


def _tracked_fixture(list_name, slug, test_name, unit=None, unit_type_name="TrueBeam"):
    """A tracked series in the given scope area (list prefix decides)."""
    cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
    user, _ = User.objects.get_or_create(
        username="lane_tests", defaults={"is_staff": True}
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
    if unit is None:
        tipe = qa_utils.create_unit_type(name=unit_type_name)
        unit = qa_utils.create_unit(tipe=tipe)
    utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    return unit, test, series


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestLaneSeparationViews(TestCase):
    """The clinical dashboard/table surfaces list no MPC series (task 2.2)."""

    @classmethod
    def setUpTestData(cls):
        cls.clinical_unit, _, _ = _tracked_fixture(
            "Daily Constancy Check", "kv_dose_output", "75 kV Dose Output"
        )
        cls.mpc_unit, _, _ = _tracked_fixture(
            "MPC: Beam Checks",
            "beamgroup_beamoutputchange_per_6x",
            "6X Beam Output Change",
        )
        cls.user = User.objects.create_user("laneview", "x@y.z", "pw")
        perm = Permission.objects.get(codename="can_view_charts")
        cls.user.user_permissions.add(perm)

    def setUp(self):
        cache.delete("spc_lane_series_pks:clinical")
        cache.delete("spc_lane_series_pks:mpc")
        cache.delete("spc_dashboard_context")
        self.client.force_login(self.user)

    def tearDown(self):
        cache.delete("spc_lane_series_pks:clinical")
        cache.delete("spc_lane_series_pks:mpc")
        cache.delete("spc_dashboard_context")

    def test_dashboard_excludes_mpc_series(self):
        """The dashboard matrix lists machines via their series: the MPC
        unit must not appear, the clinical unit must."""
        response = self.client.get(reverse("spc:dashboard"))
        assert response.status_code == 200
        html = response.content.decode()
        assert self.clinical_unit.name in html  # clinical machine present
        assert self.mpc_unit.name not in html  # MPC machine absent

    def test_class_table_excludes_mpc_series(self):
        response = self.client.get(reverse("spc:overview"))
        assert response.status_code == 200
        html = response.content.decode()
        assert "75 kV Dose Output" in html
        assert "Beam Output Change" not in html

    def test_class_tabs_unchanged(self):
        response = self.client.get(reverse("spc:overview"))
        html = response.content.decode()
        for label in ("Treatment", "Simulation", "Dosimetry"):
            assert label in html
        for cls_slug in ("treatment", "simulation", "dosimetry"):
            url = reverse("spc:class-table", kwargs={"slug": cls_slug})
            assert self.client.get(url).status_code == 200

    def test_lane_pk_map_partitions(self):
        from qatrack.spc.services.lanes import lane_series_pks

        clinical = lane_series_pks("clinical")
        mpc = lane_series_pks("mpc")
        assert clinical and mpc
        assert not (set(clinical) & set(mpc))
        assert (
            len(clinical) + len(mpc)
            == spc_models.SpcSeries.objects.filter(enabled=True).count()
        )
