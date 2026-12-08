"""Backdated catch-up tests (change spc-clinical-boards, tasks 0.1/0.2).

The watermark poll can never see sessions imported into QATrack after the
watermark passed their date; the catch-up path selects qualifying instances
with no analysis point regardless of the watermark (bounded by the newest
held point), and an insertion inside held history triggers a FULL
re-segmentation instead of the append path (design D12).
"""

import datetime
from unittest import mock

import pytest
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.scope import resolve_series_spec
from qatrack.spc.services.ingest import ensure_series, ingest_series
from qatrack.spc.services.nightly import incremental_pass
from qatrack.spc.tests.test_ingest import make_area_fixture

pytestmark = pytest.mark.django_db


def _add_instance(utc, test, value, when):
    uti, _ = qa_models.UnitTestInfo.objects.get_or_create(unit=utc.unit, test=test)
    tli = qa_utils.create_test_list_instance(
        unit_test_collection=utc, work_completed=when
    )
    return qa_utils.create_test_instance(
        tli, unit_test_info=uti, value=value, work_completed=when
    )


def _seed_series(**kwargs):
    unit, test, _, utc = make_area_fixture(**kwargs)
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    return series, utc, test


def test_backdated_session_gains_points():
    """A session imported after the watermark is analysed (task 0.1)."""
    series, utc, test = _seed_series(
        list_name="MPC: Beam Checks CU",
        slug="beamgroup_beamoutputchange_per_cu",
        test_name="CU Beam Output Change",
    )
    t2 = timezone.now() - datetime.timedelta(days=1)
    _add_instance(utc, test, 0.5, t2)
    ingest_series(series)
    series.refresh_from_db()
    watermark = series.last_watermark
    assert watermark is not None

    # the batch backfill pattern: a session DATED below the watermark that
    # only reaches QATrack now
    t_back = t2 - datetime.timedelta(days=3)
    _add_instance(utc, test, 0.4, t_back)

    stats = ingest_series(series)
    assert stats["points"] == 1
    assert stats["catchup"] == 1
    assert stats["resegmented"] == 1
    points = list(
        models.SpcPoint.objects.filter(series=series).order_by("work_completed")
    )
    assert len(points) == 2
    assert points[0].work_completed == t_back
    assert points[0].value_clean == pytest.approx(0.4)
    series.refresh_from_db()
    assert series.last_watermark == watermark  # watermark never moves backwards

    # re-running the ingest does not duplicate (spec: exactly one point)
    with mock.patch("qatrack.spc.services.recompute.recompute_series_tail") as spy:
        stats2 = ingest_series(series)
    assert stats2["points"] == 0 and stats2["catchup"] == 0
    assert not spy.called  # quiet poll: no recompute at all
    assert models.SpcPoint.objects.filter(series=series).count() == 2


def test_incremental_pass_visits_backdated_series():
    """The nightly/tick prefilter must visit a series whose instance history
    outgrew its held points, and still skip quiet neighbours."""
    series_a, utc_a, test_a = _seed_series(
        list_name="MPC: Beam Checks CA",
        slug="beamgroup_beamoutputchange_per_ca",
        test_name="CA Beam Output Change",
    )
    series_b, utc_b, test_b = _seed_series(
        list_name="MPC: Beam Checks CB",
        slug="beamgroup_beamoutputchange_per_cb",
        test_name="CB Beam Output Change",
    )

    t = timezone.now() - datetime.timedelta(days=5)
    _add_instance(utc_b, test_b, 0.5, t)
    ingest_series(series_b)  # b fully covered; quiet from here on
    _add_instance(utc_a, test_a, 0.5, t)
    ingest_series(series_a)
    # a's backdated arrival: dated below the watermark, created now
    _add_instance(utc_a, test_a, 0.4, t - datetime.timedelta(days=1))

    out = incremental_pass()
    assert out["series"] == 1  # only series_a visited
    assert out["points"] == 1
    assert out["resegmented"] == 1
    assert models.SpcPoint.objects.filter(series=series_a).count() == 2

    # second pass: nothing missing anywhere -> quiet
    out2 = incremental_pass()
    assert out2["series"] == 0 and out2["points"] == 0


def test_older_points_rebuild_across_inserted_region():
    """Inserting older points re-segments the MERGED history (task 0.2):
    the full path runs (not the tail), the inserted region is processed by
    the rebuild, and a later append goes back to the tail path."""
    from qatrack.spc.services import recompute as recompute_mod

    series, utc, test = _seed_series(
        list_name="MPC: Beam Checks CR",
        slug="beamgroup_beamoutputchange_per_cr",
        test_name="CR Beam Output Change",
    )

    # 65 held points on a flat line (settle window is 60 for daily tier)
    base = timezone.now().replace(microsecond=0) - datetime.timedelta(days=70)
    for i in range(65):
        t = base + datetime.timedelta(hours=24 * i)
        _add_instance(utc, test, 1.0 + (i % 3) * 0.01, t)
    ingest_series(series)
    assert series.points.count() == 65
    newest_held = (
        series.points.order_by("-work_completed")
        .values_list("work_completed", flat=True)
        .first()
    )

    # two outlier readings land in the MIDDLE of that history
    t_mid = base + datetime.timedelta(hours=24 * 40)
    _add_instance(utc, test, 5.0, t_mid)
    _add_instance(utc, test, 5.0, t_mid + datetime.timedelta(hours=1))

    with (
        mock.patch.object(
            recompute_mod, "recompute_series", wraps=recompute_mod.recompute_series
        ) as full_spy,
        mock.patch.object(
            recompute_mod,
            "recompute_series_tail",
            wraps=recompute_mod.recompute_series_tail,
        ) as tail_spy,
    ):
        stats = ingest_series(series)
    assert stats["points"] == 2
    assert full_spy.called and not tail_spy.called  # full rebuild, not append

    inserted = list(
        models.SpcPoint.objects.filter(series=series, value_clean=5.0).order_by(
            "work_completed"
        )
    )
    assert len(inserted) == 2
    for point in inserted:
        # processed by the rebuild's Hampel pass inside the segment — proof
        # the segmentation crossed the inserted region
        assert point.filtered
        assert point.filter_reason == "hampel outlier"
        assert point.segment_id is not None
    # and the rebuild produced fresh segment rows over the merged history
    assert series.segments.count() >= 1
    assert newest_held is not None

    # the append path stays consistent: a NEWER session evaluates via tail
    t_new = newest_held + datetime.timedelta(days=1)
    _add_instance(utc, test, 1.01, t_new)
    with (
        mock.patch.object(
            recompute_mod, "recompute_series", wraps=recompute_mod.recompute_series
        ) as full_spy2,
        mock.patch.object(
            recompute_mod,
            "recompute_series_tail",
            wraps=recompute_mod.recompute_series_tail,
        ) as tail_spy2,
    ):
        stats2 = ingest_series(series)
    assert stats2["points"] == 1 and stats2["catchup"] == 0
    assert tail_spy2.called and not full_spy2.called


def test_spc_coverage_reports_gaps_then_zero():
    """The read-only coverage report (task 0.3): a backdated import is
    visible as a per-area gap, and a clean registry reads zero."""
    from io import StringIO

    from django.core.management import call_command

    series, utc, test = _seed_series(
        list_name="Daily Constancy Check",
        slug="kv75doseoutputcov",
        test_name="75 kV Dose Output Coverage",
    )
    t = timezone.now() - datetime.timedelta(days=2)
    _add_instance(utc, test, 100.0, t)
    ingest_series(series)
    # backdated arrival, not yet analysed
    _add_instance(utc, test, 99.0, t - datetime.timedelta(days=1))

    out = StringIO()
    call_command("spc_coverage", stdout=out)
    text = out.getvalue()
    assert "daily_constancy" in text
    assert "missing=1" in text
    assert "series=1" in text

    # the catch-up heals the gap -> the report reads clean/zero
    ingest_series(series)
    out = StringIO()
    call_command("spc_coverage", stdout=out)
    text = out.getvalue()
    assert "clean" in text
    assert "total: 0 missing" in text
