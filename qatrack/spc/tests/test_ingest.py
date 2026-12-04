"""Tests for scope resolution, series sync and watermark ingestion (tasks 2.1–2.3)."""

import datetime
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.scope import resolve_series_spec
from qatrack.spc.services.ingest import ensure_series, ingest_series

pytestmark = pytest.mark.django_db


def _make_test(name, slug, test_type="simple"):
    from django.contrib.auth import get_user_model

    cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
    user, _ = get_user_model().objects.get_or_create(
        username="spc_tests", defaults={"is_staff": True}
    )
    return qa_models.Test.objects.create(
        name=name,
        slug=slug,
        type=test_type,
        category=cat,
        created_by=user,
        modified_by=user,
    )


def make_area_fixture(
    list_name="MPC: Beam Checks",
    slug="beamgroup_beamoutputchange_per_6x",
    test_type="simple",
    test_name="6X Beam Output Change",
):
    unit = qa_utils.create_unit()
    test = _make_test(test_name, slug, test_type)
    test_list = qa_utils.create_test_list(name=list_name)
    qa_utils.create_test_list_membership(test_list, test)
    utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
    return unit, test, test_list, utc


def test_mpc_output_spec():
    unit, test, _, utc = make_area_fixture()
    spec = resolve_series_spec(unit, utc, test)
    assert spec is not None
    assert spec.forecast_eligible is True
    assert spec.forecast_levels == [0.01, 0.02, 0.03]
    assert spec.fleet_eligible is False
    assert spec.tier == "daily"
    assert spec.energy == "6x"
    assert spec.metric_family == "beamgroup_beamoutputchange"


def test_mpc_geometry_is_fleet_eligible():
    unit, test, _, utc = make_area_fixture(
        slug="isocentergroup_isocentersize_mm_6x", test_name="Isocenter size"
    )
    spec = resolve_series_spec(unit, utc, test)
    assert (
        spec is not None
        and spec.fleet_eligible is True
        and spec.forecast_eligible is False
    )


def test_non_numeric_excluded():
    unit, test, _, utc = make_area_fixture(test_type="boolean", test_name="Beam on")
    assert resolve_series_spec(unit, utc, test) is None


def test_hdr_excluded():
    unit, test, _, utc = make_area_fixture(list_name="5.Tmt.HDR. Pretreatment")
    assert resolve_series_spec(unit, utc, test) is None


def test_dxr_kv_output_tracked():
    unit, test, _, utc = make_area_fixture(
        list_name="Daily Constancy Check",
        slug="kv75doseoutput",
        test_name="75 kV Dose Output",
    )
    spec = resolve_series_spec(unit, utc, test)
    assert spec is not None and spec.forecast_eligible is True
    assert spec.area.name == "daily_constancy"


def test_sync_idempotent():
    make_area_fixture()
    call_command("spc_sync_series")
    assert models.SpcSeries.objects.count() == 1
    out = StringIO()
    call_command("spc_sync_series", stdout=out)
    assert models.SpcSeries.objects.count() == 1
    assert "created=0" in out.getvalue()


def _add_instance(utc, test, value, when):
    uti, _ = qa_models.UnitTestInfo.objects.get_or_create(unit=utc.unit, test=test)
    tli = qa_utils.create_test_list_instance(
        unit_test_collection=utc, work_completed=when
    )
    ti = qa_utils.create_test_instance(
        tli, unit_test_info=uti, value=value, work_completed=when
    )
    return ti


def test_ingest_plausibility_and_watermark():
    unit, test, _, utc = make_area_fixture()
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    t1 = timezone.now() - datetime.timedelta(days=2)
    t2 = timezone.now() - datetime.timedelta(days=1)
    _add_instance(utc, test, 83.49, t1)  # garbage (physical range ±5 %)
    _add_instance(utc, test, 0.5, t2)  # clean

    stats = ingest_series(series)
    assert stats["points"] == 2 and stats["filtered"] == 1
    points = list(
        models.SpcPoint.objects.filter(series=series).order_by("work_completed")
    )
    assert points[0].filtered and points[0].filter_reason == "physical range"
    assert points[1].value_clean == pytest.approx(0.5)
    series.refresh_from_db()
    assert series.last_watermark == t2

    # second poll is a no-op
    stats2 = ingest_series(series)
    assert stats2["points"] == 0


def test_quiet_ingest_skips_tail_recompute():
    """A no-op poll must NOT re-run the tail recompute (it reloads the whole
    open slice and re-runs PELT — the cost that made 15-min ticks take
    ~50 min across the registry)."""
    from unittest import mock

    from qatrack.spc.services import recompute as recompute_mod

    unit, test, _, utc = make_area_fixture()
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    _add_instance(utc, test, 0.5, timezone.now() - datetime.timedelta(days=1))

    with mock.patch.object(
        recompute_mod,
        "recompute_series_tail",
        wraps=recompute_mod.recompute_series_tail,
    ) as spy:
        ingest_series(series)  # new points -> tail recompute runs
        assert spy.called
        spy.reset_mock()
        ingest_series(series)  # quiet poll -> skipped
        assert not spy.called

    stats = ingest_series(series)
    assert stats["points"] == 0


def test_incremental_pass_prefilters_untouched_series():
    """The tick's SQL pre-select must skip series whose watermark already
    covers their data, so a quiet registry sweeps in seconds."""
    from qatrack.spc.services.nightly import incremental_pass

    unit_a, test_a, _, utc_a = make_area_fixture(
        list_name="MPC: Beam Checks A",
        slug="beamgroup_beamoutputchange_per_6a",
        test_name="6A Beam Output Change",
    )
    unit_b, test_b, _, utc_b = make_area_fixture(
        list_name="MPC: Beam Checks B",
        slug="beamgroup_beamoutputchange_per_6b",
        test_name="6B Beam Output Change",
    )
    series_a, _ = ensure_series(
        unit_a, test_a, resolve_series_spec(unit_a, utc_a, test_a)
    )
    series_b, _ = ensure_series(
        unit_b, test_b, resolve_series_spec(unit_b, utc_b, test_b)
    )
    _add_instance(utc_a, test_a, 0.5, timezone.now() - datetime.timedelta(hours=2))
    _add_instance(utc_b, test_b, 0.5, timezone.now() - datetime.timedelta(days=5))
    ingest_series(series_b)  # watermark covers b's data; a stays fresh

    out = incremental_pass()
    assert out["series"] == 1  # only series_a iterated
    assert out["points"] == 1
    series_a.refresh_from_db()
    series_b.refresh_from_db()
    assert series_b.last_watermark is not None


def test_dedup_first_visit_is_cheap_for_backfilled_series():
    """A watermark-None series whose points already cover its instances
    (backfill ran, stamp never landed) must re-ingest NOTHING and skip the
    tail recompute — yet still get its watermark stamped."""
    from unittest import mock

    from qatrack.spc.services import recompute as recompute_mod

    unit, test, _, utc = make_area_fixture(
        list_name="MPC: Beam Checks C",
        slug="beamgroup_beamoutputchange_per_6c",
        test_name="6C Beam Output Change",
    )
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    _add_instance(utc, test, 0.5, timezone.now() - datetime.timedelta(days=1))
    ingest_series(series)
    series.refresh_from_db()
    stamp = series.last_watermark
    n_points = series.points.count()

    # as if the stamp had never landed (the stuck-registry state)
    series.last_watermark = None
    series.save(update_fields=["last_watermark"])

    with mock.patch.object(recompute_mod, "recompute_series_tail") as spy:
        stats = ingest_series(series)
    assert stats["points"] == 0  # dedup-first: nothing rebuilt
    assert not spy.called  # no PELT on fully-covered history
    assert series.points.count() == n_points
    series.refresh_from_db()
    assert series.last_watermark == stamp


def test_empty_queryset_series_get_stamped_from_points():
    """Backfilled-then-cleanup series: every instance flagged skipped, so
    new_instances_queryset is empty — the watermark must still stamp from
    the newest held point, or the tick re-visits the series forever."""
    unit, test, _, utc = make_area_fixture(
        list_name="MPC: Beam Checks D",
        slug="beamgroup_beamoutputchange_per_6d",
        test_name="6D Beam Output Change",
    )
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    ti = _add_instance(utc, test, 0.5, timezone.now() - datetime.timedelta(days=1))
    ingest_series(series)
    series.refresh_from_db()
    stamp = series.last_watermark

    # simulate the myQA cleanup flagging the instance skipped
    ti.skipped = True
    ti.save(update_fields=["skipped"])
    series.last_watermark = None
    series.save(update_fields=["last_watermark"])

    stats = ingest_series(series)
    assert stats["points"] == 0
    series.refresh_from_db()
    assert series.last_watermark == stamp


def test_list_migration_keeps_series():
    unit, test, _, utc = make_area_fixture()
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    t1 = timezone.now() - datetime.timedelta(days=1)
    _add_instance(utc, test, 0.4, t1)
    ingest_series(series)

    # the test moves to a replacement list (chamber Q -> Quarterly pattern)
    new_list = qa_utils.create_test_list(name="2.Phys.Chamber.Q - Quarterly")
    qa_utils.create_test_list_membership(new_list, test)
    utc2 = qa_utils.create_unit_test_collection(unit=unit, test_collection=new_list)
    call_command("spc_sync_series")

    assert (
        models.SpcSeries.objects.filter(unit=unit, test=test).count() == 1
    )  # identity survives
    t2 = timezone.now()
    _add_instance(utc2, test, 0.6, t2)
    series.refresh_from_db()
    stats = ingest_series(series)
    assert stats["points"] == 1


def test_bank_residual_derived_series():
    unit = qa_utils.create_unit()
    leaf_specs = [
        ("collimationdevicesgroup_mlcgroup_mlcposition0_mlcleavesa_mlcleaf1_mm", 0.1),
        ("collimationdevicesgroup_mlcgroup_mlcposition0_mlcleavesa_mlcleaf2_mm", 0.3),
        ("collimationdevicesgroup_mlcgroup_mlcposition0_mlcleavesb_mlcleaf1_mm", 0.2),
        ("collimationdevicesgroup_mlcgroup_mlcposition0_mlcleavesb_mlcleaf2_mm", 0.4),
    ]
    tests, series_map = [], {}
    leaf_list = qa_utils.create_test_list(name="MPC Leaf Checks: Collimation Devices")
    for slug, _value in leaf_specs:
        t = _make_test(slug, slug)
        qa_utils.create_test_list_membership(leaf_list, t)
        tests.append(t)
    utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=leaf_list)

    when = timezone.now()
    tli = qa_utils.create_test_list_instance(
        unit_test_collection=utc, work_completed=when
    )
    for (slug, value), test in zip(leaf_specs, tests):
        spec = resolve_series_spec(unit, utc, test)
        assert spec is not None and spec.derived == {
            "kind": "bank_residual",
            "group": ["position", "bank"],
        }
        series_map[slug], _ = ensure_series(unit, test, spec)
        uti, _ = qa_models.UnitTestInfo.objects.get_or_create(unit=unit, test=test)
        qa_utils.create_test_instance(
            tli, unit_test_info=uti, value=value, work_completed=when
        )

    residuals = []
    for (slug, _value), test in zip(leaf_specs, tests):
        stats = ingest_series(series_map[slug])
        assert stats["derived"] == 1
    residuals = list(
        models.SpcPoint.objects.filter(
            series__derived_kind=models.SpcSeries.KIND_BANK_RESIDUAL
        )
    )
    assert len(residuals) == 4

    # bank A mean = 0.2 -> residuals -0.1/+0.1 ; bank B mean = 0.3 -> -0.1/+0.1
    values = sorted(round(p.value_clean, 6) for p in residuals)
    assert values == [-0.1, -0.1, 0.1, 0.1]
