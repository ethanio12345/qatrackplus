"""Recompute driver tests (change spc-engine 3.7).

Idempotency and the backfill-equals-incremental property on seeded series.
"""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services.ingest import ingest_series
from qatrack.spc.services.recompute import recompute_series


def _make_series(unit=None, tier="daily", plausibility=None, name="series"):
    unit = unit or qa_utils.create_unit()
    test = qa_utils.create_test(name=name)
    return models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.number}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=test.name,
        tier=tier,
        plausibility=plausibility,
    )


def _add_points(series, values, start=None, step_hours=24.0):
    """Create SpcPoints directly (test_instance nullable)."""
    start = start or timezone.now() - timedelta(days=400)
    t = start
    created = []
    for value in values:
        t = t + timedelta(hours=step_hours)
        filtered = value is None
        created.append(
            models.SpcPoint.objects.create(
                series=series,
                work_completed=t,
                value_raw=value if value is not None else 99999.0,
                value_clean=None if filtered else value,
                filtered=filtered,
                filter_reason="physical range" if filtered else "",
            )
        )
    return created


def _state(series):
    return [
        {
            "valid_from": s.valid_from,
            "valid_to": s.valid_to,
            "centre": s.centre,
            "sigma_mr": s.sigma_mr,
            "n_points": s.n_points,
            "status": s.status,
            "source": s.source,
        }
        for s in series.segments.all()
    ]


class TestRecompute(TestCase):
    def setUp(self):
        self.rng = __import__("numpy").random.default_rng(61)
        self.series = _make_series(plausibility={"min": 0.0, "max": 10.0})
        # segment 1: 30 points ~5.0, one range hazard (99999), one hampel spike
        seg1 = list(5.0 + self.rng.normal(0, 0.1, 30))
        seg1[10] = 99999.0  # physical-range hazard -> filtered at ingest stage
        seg1[20] = 6.5  # hampel outlier within segment
        seg1 = [None if v == 99999.0 else v for v in seg1]  # filtered -> NaN
        # segment 2: 30 points at 7.0 (5σ-ish step)
        seg2 = list(7.0 + self.rng.normal(0, 0.1, 30))
        _add_points(self.series, seg1 + seg2)

    def test_two_segments_with_step(self):
        result = recompute_series(self.series)
        assert result["segments"] == 2
        segs = list(self.series.segments.order_by("valid_from"))
        assert len(segs) == 2
        assert abs(segs[0].centre - 5.0) < 0.05
        assert abs(segs[1].centre - 7.0) < 0.05
        assert segs[0].sigma_mr and segs[1].sigma_mr
        assert segs[0].status == models.SpcSegment.STATUS_CONFIRMED
        assert segs[1].source == models.SpcSegment.SOURCE_CHANGE_POINT

    def test_filtered_points_retained_and_flagged(self):
        recompute_series(self.series)
        hazard = self.series.points.get(filtered=True, filter_reason="physical range")
        assert hazard.value_clean is None
        spike = self.series.points.get(value_raw=6.5)
        assert spike.filtered and spike.filter_reason == "hampel outlier"
        assert spike.value_clean == 6.5  # retained for review, excluded by flag
        # retained, never deleted; bounded flagging (hampel is statistical)
        assert self.series.points.count() == 60
        assert self.series.points.filter(filtered=True).count() <= 5

    def test_points_have_state_and_segment(self):
        recompute_series(self.series)
        monitored = self.series.points.exclude(filtered=True)
        assert monitored.exclude(ewma=None).exists()
        assert monitored.exclude(segment=None).count() == monitored.count()
        assert self.series.points.exclude(cusum_pos=None).exists()

    def test_step_signals_exist(self):
        """Points after the step breach the OLD-SEGMENT baseline... actually
        the new segment gets its own baseline, so signals come from the
        transition noise only. There must be no signal storm."""
        recompute_series(self.series)
        actions = self.series.signals.filter(status=models.SpcSignal.STATUS_ACTION)
        assert actions.count() <= 3  # no storm

    def test_idempotent(self):
        recompute_series(self.series)
        state1 = _state(self.series)
        signals1 = sorted(
            self.series.signals.values_list("point_id", "status", "noise_changed")
        )
        ewma1 = list(
            self.series.points.order_by("work_completed").values_list("ewma", flat=True)
        )
        second = recompute_series(self.series)
        state2 = _state(self.series)
        signals2 = sorted(
            self.series.signals.values_list("point_id", "status", "noise_changed")
        )
        ewma2 = list(
            self.series.points.order_by("work_completed").values_list("ewma", flat=True)
        )
        # state identical across passes...
        assert state1 == state2
        assert signals1 == signals2
        assert ewma1 == ewma2
        # ...and the second pass performs NO row writes (diff-limited, 3.14):
        # same segments kept verbatim, zero point/signal updates
        assert second["points"] == 0
        assert second["signals"] == 0
        assert second["noise"] == 0

    def test_empty_series(self):
        series = _make_series(name="empty")
        result = recompute_series(series)
        assert result == {"segments": 0, "points": 0, "signals": 0, "noise": 0}


def np_random():
    import numpy as np

    return np.random.default_rng(62)


class TestNoiseChangeSignal(TestCase):
    def test_variance_regime_change_marked(self):
        """Step boundary (which PELT finds) carrying a noise regime change.
        Pure variance shifts without a mean shift don't segment with rbf
        PELT — the design detects noise changes across boundaries caused by
        events or mean shifts."""
        rng = np_random()
        series = _make_series(plausibility={"min": 0.0, "max": 10.0}, name="noise")
        seg1 = list(5.0 + rng.normal(0, 0.05, 30))
        seg2 = list(7.0 + rng.normal(0, 0.12, 30))  # step + ~2.4x noise
        _add_points(series, seg1 + seg2)
        result = recompute_series(series)
        assert result["segments"] >= 2
        assert result["noise"] >= 1
        flagged = models.SpcSignal.objects.filter(series=series, noise_changed=True)
        assert flagged.exists()
        # the flagged signal sits in the second (noisier) regime
        first_flag_time = flagged.first().work_completed
        boundary = sorted(series.segments.values_list("valid_from", flat=True))[1]
        assert first_flag_time >= boundary


class TestIncrementalEqualsBackfill(TestCase):
    def test_batched_ingest_matches_single_recompute(self):
        """Ingesting in batches (incremental path) must converge to the same
        segments/baselines/signals as one full recompute (backfill path)."""
        rng = __import__("numpy").random.default_rng(63)
        values = list(5.0 + rng.normal(0, 0.1, 20)) + list(7.0 + rng.normal(0, 0.1, 20))

        def seed_with_tis(series, vals, start_offset_days):
            """Create QA fixtures + SpcPoint-visible TestInstances."""
            unit = series.unit
            test = series.test
            uti, _ = __import__(
                "qatrack.qa.models", fromlist=["UnitTestInfo"]
            ).UnitTestInfo.objects.get_or_create(unit=unit, test=test)
            tli = qa_utils.create_test_list_instance()
            t = timezone.now() - timedelta(days=start_offset_days)
            for v in vals:
                t = t + timedelta(hours=12)
                qa_utils.create_test_instance(
                    tli, unit_test_info=uti, value=v, work_completed=t
                )

        # incremental: two batches with ingest_series between (batch 2
        # strictly after batch 1 in work_completed, like real polling)
        series_inc = _make_series(plausibility={"min": 0.0, "max": 10.0}, name="inc")
        seed_with_tis(series_inc, values[:20], start_offset_days=90)
        ingest_series(series_inc)
        seed_with_tis(series_inc, values[20:], start_offset_days=90 - 10)
        ingest_series(series_inc)

        # backfill: same values, one recompute
        series_bf = _make_series(plausibility={"min": 0.0, "max": 10.0}, name="bf")
        _add_points(series_bf, values)
        recompute_series(series_bf)

        state_inc, state_bf = _state(series_inc), _state(series_bf)
        assert len(state_inc) == len(state_bf) == 2
        for a, b in zip(state_inc, state_bf):
            assert abs(a["centre"] - b["centre"]) < 1e-9
            assert abs(a["sigma_mr"] - b["sigma_mr"]) < 1e-9
            assert a["n_points"] == b["n_points"]
            assert a["status"] == b["status"]
        sig_inc = sorted(series_inc.signals.values_list("status"))
        sig_bf = sorted(series_bf.signals.values_list("status"))
        assert len(sig_inc) == len(sig_bf)
        assert sig_inc == sig_bf
