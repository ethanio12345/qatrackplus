"""Append-path (tail recompute) tests — change spc-engine 3.12/3.13.

The spec requirement: batched tail ingestion produces EXACTLY the same
segments/baselines/signals/point state as one full recompute, and settled
rows are never rewritten.
"""

import datetime

import numpy as np
from django.test import TestCase
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services.recompute import (
    recompute_series,
    recompute_series_tail,
)


def _aware(y, m, d, hour=9):
    return timezone.make_aware(datetime.datetime(y, m, d, hour, 0))


def _make_series(unit=None, name="output", tier="daily"):
    unit = unit or qa_utils.create_unit()
    test = qa_utils.create_test(name=name)
    return models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=tier,
    )


def _add_points(series, values, start):
    """Append points DAILY, continuing from the series' last point date.

    Timestamps use fixed-offset UTC arithmetic (never wall-clock) so batched
    appends and fresh from-scratch runs produce identical stamps regardless
    of the settings timezone's DST rules.
    """
    last = series.points.order_by("-work_completed").first()
    if last is not None:
        t = last.work_completed.astimezone(datetime.UTC)
    else:
        t = start.astimezone(datetime.UTC)
    created = []
    for v in values:
        t += datetime.timedelta(hours=24)
        created.append(
            models.SpcPoint(
                series=series,
                work_completed=t,
                value_raw=float(v) if v is not None else 99999.0,
                value_clean=float(v) if v is not None else None,
                filtered=v is None,
                filter_reason="physical range" if v is None else "",
            )
        )
    return models.SpcPoint.objects.bulk_create(created, batch_size=1000)


def _state(series):
    return [
        (
            str(s.valid_from),
            str(s.valid_to),
            s.centre,
            s.sigma_mr,
            s.n_points,
            s.source,
            s.status,
        )
        for s in series.segments.all()
    ]


def _point_state(series):
    return [
        (
            str(p.work_completed),
            p.segment.valid_from if p.segment else None,
            p.ewma,
            p.cusum_pos,
            p.cusum_neg,
            p.provisional,
            p.filtered,
        )
        for p in series.points.order_by("work_completed")
    ]


def _signal_state(series):
    return sorted(
        (str(s.work_completed), tuple(sorted(s.rule_outcomes)), s.status)
        for s in series.signals.all()
    )


class TailEquivalenceBase(TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(61)
        self.series = _make_series()
        self.start = _aware(2026, 1, 1)

    def full_state(self):
        return (
            _state(self.series),
            _point_state(self.series),
            _signal_state(self.series),
        )

    def assert_tail_equals_full(self, values):
        """Batched ingestion via the tail path == one full recompute."""
        half = len(values) // 2
        _add_points(self.series, values[:half], self.start)
        recompute_series(self.series)
        _add_points(self.series, values[half:], self.start)
        for _ in range(3):  # several small appends, several tail passes
            recompute_series_tail(self.series)
        tail_state = self.full_state()

        # reference: full recompute from scratch on the same data
        for p in self.series.points.all():
            p.delete()
        models.SpcSegment.objects.all().delete()
        models.SpcSignal.objects.all().delete()
        _add_points(self.series, values, self.start)
        recompute_series(self.series)
        assert tail_state == self.full_state()


class TestTailEquivalence(TailEquivalenceBase):
    def test_step(self):
        seg1 = list(5.0 + self.rng.normal(0, 0.1, 40))
        seg2 = list(7.0 + self.rng.normal(0, 0.1, 40))
        self.assert_tail_equals_full(seg1 + seg2)

    def test_step_inside_appended_batch_splits_open_segment(self):
        """A step landing entirely in the new points splits the open segment."""
        seg1 = list(5.0 + self.rng.normal(0, 0.1, 40))
        seg2 = list(9.0 + self.rng.normal(0, 0.1, 30))
        self.assert_tail_equals_full(seg1 + seg2)
        assert len(self.series.segments.all()) == 2

    def test_drift(self):
        drift = np.linspace(0, 0.8, 80)
        values = list(5.0 + self.rng.normal(0, 0.1, 80) + drift)
        self.assert_tail_equals_full(values)

    def test_hazard_and_spike(self):
        values = list(5.0 + self.rng.normal(0, 0.1, 60))
        values[20] = 99999.0  # physical hazard
        values[40] = 7.0  # hampel spike
        values = [None if v == 99999.0 else v for v in values]
        self.assert_tail_equals_full(values)

    def test_event_boundary_in_history(self):
        seg1 = list(5.0 + self.rng.normal(0, 0.1, 30))
        seg2 = list(8.0 + self.rng.normal(0, 0.1, 30))
        _add_points(self.series, seg1, self.start)
        recompute_series(self.series)
        event = models.SpcEvent.objects.create(
            unit=self.series.unit,
            date=(_aware(2026, 1, 31)).date(),
            type=models.SpcEvent.TYPE_MACHINE_CALIBRATION,
            source=models.SpcEvent.SOURCE_MANUAL,
            status=models.SpcEvent.STATUS_CONFIRMED,
        )
        event.affected_series.set([self.series])
        recompute_series(self.series)
        assert len(self.series.segments.all()) == 2  # event enforced
        # append after the event: tail path keeps the event boundary
        _add_points(self.series, seg2, self.start)
        recompute_series_tail(self.series)
        recompute_series_tail(self.series)
        assert len(self.series.segments.all()) == 2
        states = _state(self.series)
        # the event boundary is enforced (durably, from the SpcEvent row —
        # segment source stays statistical per the 4.4 design)
        assert states[1][5] == models.SpcSegment.SOURCE_CHANGE_POINT
        assert str(self.series.segments.all()[1].valid_from)[:10] == "2026-01-31"


class TestSettledImmutability(TailEquivalenceBase):
    def test_settled_rows_untouched_by_appends(self):
        """After the settle window, appends change no settled baseline field.

        The open (settled) segment keeps growing, so its own row's n_points /
        valid_to advance — but centre and sigma are frozen by construction.
        """
        rng = np.random.default_rng(44)
        settled = list(5.0 + rng.normal(0, 0.1, 60))
        _add_points(self.series, settled, self.start)
        recompute_series(self.series)
        settled_segment = self.series.segments.first()
        assert settled_segment is not None
        frozen = (settled_segment.centre, settled_segment.sigma_mr)
        before_points = _point_state(self.series)

        _add_points(self.series, list(5.0 + rng.normal(0, 0.1, 20)), self.start)
        recompute_series_tail(self.series)

        # the open segment row was rebuilt (it grew); its baseline is frozen
        current = self.series.segments.first()
        assert (current.centre, current.sigma_mr) == frozen
        # settled points keep their evaluation state
        assert _point_state(self.series)[:60] == before_points[:60]
        # the open segment covers all 80 points with the frozen baseline
        assert self.series.segments.count() == 1
        assert self.series.segments.first().n_points == 80

    def test_interior_boundary_in_append_splits_only_open(self):
        rng = np.random.default_rng(45)
        settled = list(5.0 + rng.normal(0, 0.1, 60))
        _add_points(self.series, settled, self.start)
        recompute_series(self.series)
        before = (
            self.series.segments.first().pk,
            self.series.segments.first().centre,
        )

        _add_points(
            self.series,
            list(9.0 + rng.normal(0, 0.1, 30)),
            self.start,
        )
        recompute_series_tail(self.series)
        segments = list(self.series.segments.order_by("valid_from"))
        assert len(segments) == 2  # settled + new open after the interior step
        assert (segments[0].pk, segments[0].centre) == before  # settled untouched
        assert segments[1].centre and abs(segments[1].centre - 9.0) < 0.2


class TestTailFallbacks(TailEquivalenceBase):
    def test_no_segments_falls_back_to_full(self):
        _add_points(self.series, list(5.0 + self.rng.normal(0, 0.1, 30)), self.start)
        result = recompute_series_tail(self.series)
        assert result["points"] > 0

    def test_repeat_full_recompute_writes_nothing(self):
        """3.14: a repeated full recompute updates no rows when unchanged."""
        values = list(5.0 + self.rng.normal(0, 0.1, 40))
        _add_points(self.series, values, self.start)
        recompute_series(self.series)
        second = recompute_series(self.series)
        assert second["points"] == 0
        assert second["signals"] == 0
        # settled segments kept verbatim (segment count unchanged, no churn)
        assert self.series.segments.count() == 1

    def test_interior_event_boundary_falls_back_to_full(self):
        """A confirmed event inside the slice forces the exact full path."""
        values = list(5.0 + self.rng.normal(0, 0.1, 30))
        _add_points(self.series, values, self.start)
        recompute_series(self.series)
        event = models.SpcEvent.objects.create(
            unit=self.series.unit,
            date=_aware(2026, 1, 20).date(),  # inside the open segment
            type=models.SpcEvent.TYPE_MACHINE_CALIBRATION,
            source=models.SpcEvent.SOURCE_MANUAL,
            status=models.SpcEvent.STATUS_CONFIRMED,
        )
        event.affected_series.set([self.series])
        # tail must detect the interior event boundary and use the full path
        result = recompute_series_tail(self.series)
        assert result["segments"] == 2  # event boundary enforced, not lost
