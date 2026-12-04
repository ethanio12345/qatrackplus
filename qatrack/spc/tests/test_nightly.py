"""Nightly operations tests — verification slice + budgeted run (3.15/3.16).

Drift = a stored boundary that moved/vanished by MORE than the PELT jump
tolerance (C1); differences within the jump are the approximation working.
"""

import datetime
import time
from unittest import mock

import numpy as np
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services import nightly
from qatrack.spc.services.recompute import recompute_series


def _aware(y, m, d, hour=9):
    return timezone.make_aware(datetime.datetime(y, m, d, hour, 0))


def _make_series(name="output", n1=40, n2=40, centre1=5.0, centre2=7.0, seed=13):
    """A series with a real step the full path always finds."""
    unit = qa_utils.create_unit(name=f"U{n1}{n2}{seed}")
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=models.SpcSeries.TIER_DAILY,
    )
    rng = np.random.default_rng(seed)
    values = list(centre1 + rng.normal(0, 0.05, n1)) + list(
        centre2 + rng.normal(0, 0.05, n2)
    )
    t = _aware(2026, 1, 1)
    for v in values:
        t += datetime.timedelta(hours=24)
        models.SpcPoint.objects.create(
            series=series, work_completed=t, value_raw=float(v), value_clean=float(v)
        )
    recompute_series(series)
    return series


def _boundary_indices(series):
    return nightly._interior_boundary_indices(series)


class VerificationBase(TestCase):
    def setUp(self):
        self.series = _make_series()
        assert _boundary_indices(self.series)  # a real interior boundary exists


class TestVerifySeries(VerificationBase):
    def test_clean_series_undrifted(self):
        detail = nightly.verify_series(self.series)
        assert detail is None
        self.series.refresh_from_db()
        assert self.series.last_full_check is not None
        assert models.SpcEvent.objects.count() == 0

    def test_moved_boundary_detected_and_documented(self):
        """Corrupt the stored boundary: the slice must catch it, store the
        full result, and raise a candidate event for the review."""
        segment = self.series.segments.last()
        segment.valid_from -= datetime.timedelta(days=10)
        segment.save()

        detail = nightly.verify_series(self.series)
        assert detail is not None
        # full result stored: the boundary is back at the true step (index ~40)
        indices = _boundary_indices(self.series)
        assert len(indices) == 1 and abs(indices[0] - 40) <= 1
        self.series.refresh_from_db()
        assert self.series.last_full_check is not None

        event = models.SpcEvent.objects.get(check_type=nightly.DRIFT_CHECK_TYPE)
        assert event.status == models.SpcEvent.STATUS_CANDIDATE
        assert event.source == models.SpcEvent.SOURCE_INFERRED
        assert (
            "verification drift" in event.note.lower() or "drift" in event.note.lower()
        )
        assert list(event.affected_series.values_list("pk", flat=True)) == [
            self.series.pk
        ]

    def test_small_boundary_shift_within_jump_tolerance_is_not_drift(self):
        """C1: a ±jump-point difference is the approximation, not drift."""
        segment = self.series.segments.last()
        # move the stored boundary by ONE point (tolerance is 1 at this size)
        first_point = self.series.points.order_by("work_completed").first()
        segment.valid_from = first_point.work_completed + datetime.timedelta(
            hours=24 * 41
        )
        segment.save()
        assert nightly.verify_series(self.series) is None
        assert models.SpcEvent.objects.count() == 0

    def test_long_series_uses_jump_tolerance(self):
        """On a >300-point series the tolerance widens to the jump setting."""
        series = _make_series(name="long", n1=200, n2=200, seed=17)
        assert nightly.jump_for_length(series.points.count()) == 10
        segment = series.segments.last()
        # shift the stored boundary by 3 points — within the jump tolerance
        first_point = series.points.order_by("work_completed").first()
        segment.valid_from = first_point.work_completed + datetime.timedelta(
            hours=24 * 203
        )
        segment.save()
        assert nightly.verify_series(series) is None


class TestVerifySlice(VerificationBase):
    def test_ordering_never_verified_first(self):
        other = _make_series(name="second", seed=23)
        self.series.last_full_check = _aware(2026, 11, 1)
        self.series.save()
        # `other` is never verified -> it must go first
        result = nightly.verify_slice(fraction=0.5)
        assert result["verified"] == 1
        other.refresh_from_db()
        assert other.last_full_check is not None
        self.series.refresh_from_db()
        assert self.series.last_full_check == _aware(2026, 11, 1)  # untouched

    def test_budget_stops_and_resumes(self):
        _make_series(name="third", seed=29)
        # a small budget verifies the first series, then stops (the check
        # runs before each verification; one verify takes ~100ms)
        result = nightly.verify_slice(
            fraction=1.0, budget_until=time.monotonic() + 0.05
        )
        assert result["verified"] == 1
        # resume: the remaining series get verified
        result = nightly.verify_slice(fraction=1.0, budget_until=None)
        assert result["verified"] == 2

    def test_fraction_targets_a_slice_of_the_registry(self):
        _make_series(name="fourth", seed=31)
        _make_series(name="fifth", seed=33)
        result = nightly.verify_slice(fraction=0.5)  # 4 series -> 2
        assert result["verified"] == 2


class TestRunNightly(VerificationBase):
    def test_orchestration_calls_ingest_then_slice(self):
        other = _make_series(name="nightly2", seed=37)
        with (
            mock.patch.object(
                nightly,
                "_newest_instance_by_series",
                return_value={
                    (self.series.unit_id, self.series.test_id): timezone.now(),
                    (other.unit_id, other.test_id): timezone.now(),
                },
            ),
            mock.patch.object(
                nightly,
                "ingest_series",
                side_effect=lambda s: {
                    "series": s.slug,
                    "points": 0,
                    "filtered": 0,
                    "derived": 0,
                },
            ) as ingest_mock,
        ):
            summary = nightly.run_nightly(
                budget_minutes_value=5, verify_fraction_value=1.0
            )
        called = [c.args[0].pk for c in ingest_mock.call_args_list]
        # recency order: never-touched series (null watermark) come last
        assert set(called) == {self.series.pk, other.pk}
        assert summary["ingest"]["series"] == 2
        assert summary["verification"]["verified"] == 2
        self.series.refresh_from_db()
        assert self.series.last_full_check is not None

    def test_watermark_prefilter_skips_quiet_series(self):
        """The aggregate map drives visitation: a series whose watermark
        already covers its newest instance is NOT ingested again."""
        self.series.last_watermark = timezone.now()  # stamped: not due
        self.series.save(update_fields=["last_watermark"])
        quiet = _make_series(name="nightlyquiet", seed=91)
        quiet.last_watermark = _aware(2026, 12, 1)
        quiet.save(update_fields=["last_watermark"])
        fresh = _make_series(name="nightlyfresh", seed=92)
        with (
            mock.patch.object(
                nightly,
                "_newest_instance_by_series",
                return_value={
                    (quiet.unit_id, quiet.test_id): _aware(
                        2026, 11, 1
                    ),  # older than WM
                    (fresh.unit_id, fresh.test_id): timezone.now(),
                },
            ),
            mock.patch.object(nightly, "ingest_series") as ingest_mock,
        ):
            nightly.run_nightly(budget_minutes_value=5, verify_fraction_value=1.0)
        called = [c.args[0].pk for c in ingest_mock.call_args_list]
        assert called == [fresh.pk]

    def test_prefilter_visits_unstamped_series_the_map_cannot_see(self):
        """A never-stamped series holding points but with NO qualifying
        instances (backfilled-then-cleanup) is invisible to the instance
        map — it must still be visited once for the stamp-from-points path."""
        self.series.last_watermark = timezone.now()  # stamped: not due
        self.series.save(update_fields=["last_watermark"])
        stuck = _make_series(name="nightlyinvisible", seed=77)
        t = timezone.make_aware(datetime.datetime(2026, 12, 1, 9))
        last = None
        for _ in range(5):
            t += datetime.timedelta(hours=24)
            last = models.SpcPoint.objects.create(
                series=stuck, work_completed=t, value_raw=1.0, value_clean=1.0
            )
        stuck.last_watermark = None
        stuck.save(update_fields=["last_watermark"])

        with (
            mock.patch.object(nightly, "_newest_instance_by_series", return_value={}),
            mock.patch.object(
                nightly, "ingest_series", wraps=nightly.ingest_series
            ) as spy,
        ):
            nightly.incremental_pass()
        assert [c.args[0].pk for c in spy.call_args_list] == [stuck.pk]
        stuck.refresh_from_db()
        assert stuck.last_watermark == last.work_completed

    def test_skip_flags(self):
        with mock.patch.object(nightly, "ingest_series") as ingest_mock:
            summary = nightly.run_nightly(skip_ingest=True, verify_fraction_value=1.0)
        assert ingest_mock.call_args_list == []
        assert "ingest" not in summary
        assert summary["verification"]["verified"] == 1

    def test_budget_stops_the_run(self):
        def slow_ingest(series):
            time.sleep(0.1)  # guarantees the budget expires mid-run
            return {"series": series.slug, "points": 0, "filtered": 0, "derived": 0}

        with (
            mock.patch.object(
                nightly,
                "_newest_instance_by_series",
                return_value={
                    (self.series.unit_id, self.series.test_id): timezone.now()
                },
            ),
            mock.patch.object(nightly, "ingest_series", side_effect=slow_ingest),
        ):
            summary = nightly.run_nightly(
                budget_minutes_value=0.001, verify_fraction_value=1.0
            )
        # budget exhausted during ingest -> verification gets nothing
        assert summary["verification"]["verified"] == 0


class TestCommand(VerificationBase):
    def test_spc_run_nightly_command(self):
        call_command(
            "spc_run_nightly",
            "--skip-ingest",
            "--verify-fraction",
            "1",
            "--budget-min",
            "5",
        )
        self.series.refresh_from_db()
        assert self.series.last_full_check is not None
