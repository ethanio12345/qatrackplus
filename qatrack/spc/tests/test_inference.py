"""Candidate-inference tests (change spc-engine 4.3).

Seeds units/series/segments directly (no points needed — inference works on
segments) and TLIs for the coincidence scan. Includes the design's seeded
scenario: a step one day after a monthly dosimetry session ranks first.
"""

import datetime

from django.test import TestCase
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services import inference

MONTHLY_DOSIMETRY_NAME = "5.Tmt.Linac.M.Dosimetry - Monthly QA"
DOWN_DAY_NAME = "5.Tmt.Linac.F - Down Day"


def _aware(y, m, d, hour=9):
    return timezone.make_aware(datetime.datetime(y, m, d, hour, 0))


def _seed_series(
    unit,
    name="output",
    centre_a=100.0,
    centre_b=105.0,
    boundary=None,
    boundary_source=models.SpcSegment.SOURCE_CHANGE_POINT,
):
    """A series with two segments: initial + a boundary at ``boundary``."""
    series = models.SpcSeries.objects.create(
        unit=unit,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"{unit.pk}-{name}",
        name=name,
        tier=models.SpcSeries.TIER_DAILY,
    )
    models.SpcSegment.objects.create(
        series=series,
        valid_from=_aware(2026, 1, 1),
        valid_to=_aware(2026, 3, 1),
        source=models.SpcSegment.SOURCE_INITIAL,
        centre=centre_a,
        sigma_mr=0.5,
        n_points=40,
        status=models.SpcSegment.STATUS_CONFIRMED,
    )
    models.SpcSegment.objects.create(
        series=series,
        valid_from=boundary or _aware(2026, 3, 2),
        valid_to=None,
        source=boundary_source,
        centre=centre_b,
        sigma_mr=0.5,
        n_points=30,
        status=models.SpcSegment.STATUS_CONFIRMED,
    )
    return series


class TestInferenceBase(TestCase):
    def setUp(self):
        self.unit = qa_utils.create_unit(name="LA524")
        self.other = qa_utils.create_unit(name="OBK15")


class TestUnexplainedBoundaries(TestInferenceBase):
    def test_change_point_boundary_found(self):
        series = _seed_series(self.unit)
        found = inference.unexplained_boundaries()
        assert len(found) == 1
        (unit, date), series_list = next(iter(found.items()))
        assert unit == self.unit
        assert date == datetime.date(2026, 3, 2)
        assert series_list == [series]

    def test_imported_event_within_window_covers(self):
        _seed_series(self.unit)
        models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 3, 3),  # +1 day from the boundary
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
        )
        assert inference.unexplained_boundaries() == {}

    def test_far_event_does_not_cover(self):
        _seed_series(self.unit)
        models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 3, 10),  # > 2 days away
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
        )
        assert len(inference.unexplained_boundaries()) == 1

    def test_void_event_releases_boundary(self):
        _seed_series(self.unit)
        models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 3, 2),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_VOID,
            voided_at=timezone.now(),
        )
        # voided candidates do not cover: the boundary is unexplained again
        assert len(inference.unexplained_boundaries()) == 1

    def test_event_sourced_segment_not_a_candidate(self):
        # boundaries that already belong to an event segment aren't statistical
        series = _seed_series(self.unit, boundary_source=models.SpcSegment.SOURCE_EVENT)
        models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 3, 2),
            type=models.SpcEvent.TYPE_MPC_REBASELINE,
            source=models.SpcEvent.SOURCE_CHECK_XML,
            status=models.SpcEvent.STATUS_CONFIRMED,
        )
        models.SpcSegment.objects.filter(series=series).update(
            event=models.SpcEvent.objects.first()
        )
        assert inference.unexplained_boundaries() == {}


class TestCoincidenceScan(TestInferenceBase):
    def _tli(self, utc_name, when, comment=""):
        from django.contrib.sites.models import Site
        from django_comments.models import Comment

        from qatrack.qa.models import TestList

        # the same UTC name may be seeded repeatedly (window-edge tests);
        # TestList.slug is UNIQUE so reuse the list if it already exists
        test_list = TestList.objects.filter(name=utc_name).first()
        if test_list is None:
            test_list = qa_utils.create_test_list(name=utc_name)
        utc = qa_utils.create_unit_test_collection(
            unit=self.unit, test_collection=test_list
        )
        tli = qa_utils.create_test_list_instance(
            unit_test_collection=utc, work_completed=when
        )
        if comment:
            Comment.objects.create(
                content_object=tli,
                user=qa_utils.create_user(),
                comment=comment,
                site=Site.objects.get_current(),
            )
        return tli

    def test_monthly_dosimetry_detected(self):
        self._tli(MONTHLY_DOSIMETRY_NAME, _aware(2026, 3, 1))
        found = inference.coincidence_scan(self.unit, datetime.date(2026, 3, 2))
        assert [c["kind"] for c in found] == ["monthly_dosimetry"]
        assert found[0]["date"] == datetime.date(2026, 3, 1)

    def test_down_day_detected(self):
        self._tli(DOWN_DAY_NAME, _aware(2026, 3, 2))
        found = inference.coincidence_scan(self.unit, datetime.date(2026, 3, 2))
        assert [c["kind"] for c in found] == ["down_day"]

    def test_comment_on_any_list_detected(self):
        self._tli(
            "Daily QA III", _aware(2026, 3, 3), comment="reset baselines after cal"
        )
        found = inference.coincidence_scan(self.unit, datetime.date(2026, 3, 2))
        assert [c["kind"] for c in found] == ["comment"]
        assert "reset baselines" in found[0]["detail"]

    def test_window_edges(self):
        # ±2 days inclusive: both edges found, outside edge missed
        self._tli(MONTHLY_DOSIMETRY_NAME, _aware(2026, 2, 28))
        self._tli(DOWN_DAY_NAME, _aware(2026, 3, 4))
        found = inference.coincidence_scan(self.unit, datetime.date(2026, 3, 2))
        assert {c["kind"] for c in found} == {"monthly_dosimetry", "down_day"}
        self._tli(MONTHLY_DOSIMETRY_NAME, _aware(2026, 2, 27))
        found = inference.coincidence_scan(self.unit, datetime.date(2026, 3, 2))
        assert len(found) == 2  # the -4d session stays out

    def test_other_unit_not_scanned(self):
        self._tli(MONTHLY_DOSIMETRY_NAME, _aware(2026, 3, 1))
        other_utc = qa_utils.create_unit_test_collection(unit=self.other)
        qa_utils.create_test_list_instance(
            unit_test_collection=other_utc, work_completed=_aware(2026, 3, 1)
        )
        assert inference.coincidence_scan(self.other, datetime.date(2026, 3, 2)) == []


class TestInferCandidates(TestInferenceBase):
    def _monthly_tli(self, when):
        test_list = qa_utils.create_test_list(name=MONTHLY_DOSIMETRY_NAME)
        utc = qa_utils.create_unit_test_collection(
            unit=self.unit, test_collection=test_list
        )
        return qa_utils.create_test_list_instance(
            unit_test_collection=utc, work_completed=when
        )

    def test_candidate_created_with_series(self):
        series = _seed_series(self.unit)
        created = inference.infer_candidates()
        assert len(created) == 1
        event = created[0]
        assert event.source == models.SpcEvent.SOURCE_INFERRED
        assert event.status == models.SpcEvent.STATUS_CANDIDATE
        assert list(event.affected_series.all()) == [series]
        assert event.type == models.SpcEvent.TYPE_UNKNOWN  # no coincidences
        assert "No coincidences" in event.note

    def test_second_run_is_noop(self):
        _seed_series(self.unit)
        inference.infer_candidates()
        assert inference.infer_candidates() == []
        assert models.SpcEvent.objects.count() == 1

    def test_step_one_day_after_monthly_session(self):
        """The design's seeded scenario: the step after a monthly session gets
        the calibration suggestion and ranks first."""
        series_a = _seed_series(self.unit, name="output", boundary=_aware(2026, 3, 2))
        _seed_series(self.other, name="output", boundary=_aware(2026, 3, 2))
        self._monthly_tli(_aware(2026, 3, 1))  # monthly session the day before

        created = inference.infer_candidates()
        assert len(created) == 2
        ranked = inference.rank_candidates(created)
        top = ranked[0]["event"]
        assert top.unit == self.unit  # monthly-coinciding candidate first
        assert top.type == models.SpcEvent.TYPE_MACHINE_CALIBRATION
        assert "Monthly dosimetry" in top.note
        assert {s.pk for s in top.affected_series.all()} == {series_a.pk}
        # the bare candidate stays unknown-typed and sorts second
        assert ranked[1]["event"].unit == self.other
        assert ranked[1]["event"].type == models.SpcEvent.TYPE_UNKNOWN

    def test_down_day_suggests_planned_service(self):
        _seed_series(self.unit)
        test_list = qa_utils.create_test_list(name=DOWN_DAY_NAME)
        utc = qa_utils.create_unit_test_collection(
            unit=self.unit, test_collection=test_list
        )
        qa_utils.create_test_list_instance(
            unit_test_collection=utc, work_completed=_aware(2026, 3, 1)
        )
        event = inference.infer_candidates()[0]
        assert event.type == models.SpcEvent.TYPE_PLANNED_SERVICE

    def test_dry_run_creates_nothing(self):
        _seed_series(self.unit)
        created = inference.infer_candidates(dry_run=True)
        assert len(created) == 1
        assert models.SpcEvent.objects.count() == 0
        # ...and the real run afterwards still creates the candidate
        assert len(inference.infer_candidates()) == 1

    def test_adjacent_boundaries_collapse(self):
        """Two series whose change points land on adjacent days = one shift,
        one candidate (the second boundary is covered by the first event)."""
        _seed_series(self.unit, name="output", boundary=_aware(2026, 3, 2))
        _seed_series(self.unit, name="flatness", boundary=_aware(2026, 3, 3))
        created = inference.infer_candidates()
        assert len(created) == 1
        assert created[0].date == datetime.date(2026, 3, 2)

    def test_rejected_candidate_not_reproposed(self):
        _seed_series(self.unit)
        inference.infer_candidates()
        models.SpcEvent.objects.update(status=models.SpcEvent.STATUS_REJECTED)
        assert inference.infer_candidates() == []


class TestMagnitude(TestInferenceBase):
    def test_magnitude_from_segment_centres(self):
        _seed_series(self.unit, centre_a=100.0, centre_b=105.0)
        created = inference.infer_candidates()
        ctx = inference.candidate_context(created[0])
        assert ctx["magnitude"] == 5.0
        assert ctx["rank_key"][2] == 5.0

    def test_ranking_prefers_larger_magnitude_when_both_bare(self):
        small = qa_utils.create_unit(name="SmallStep")
        big = qa_utils.create_unit(name="BigStep")
        _seed_series(small, centre_a=100.0, centre_b=100.5)
        _seed_series(big, centre_a=100.0, centre_b=110.0)
        created = inference.infer_candidates()
        ranked = inference.rank_candidates(created)
        assert ranked[0]["event"].unit == big
        assert ranked[1]["event"].unit == small
