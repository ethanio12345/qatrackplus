"""One-sided myQA limits (change spc-clinical-boards, tasks 1.1-1.4).

myQA ``BoundingType = 1`` rows are single-sided bounds (``LimitTendency = 1``
lower, ``2`` upper) whose thresholds myQA compares DIRECTLY against the
value — flattening them into symmetric QATrack bands made warnings and
failures import as "ok". These tests cover the verdict matrix, the one-sided
tolerance band shapes, the extract plumbing, and the session-import wiring.
"""

import datetime
import tempfile
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from qatrack.myqa_import import (
    _compute_pass_fail,
    _get_or_create_tolerance,
    extract_numeric,
    import_session,
    slugify_name,
)
from qatrack.qa import models
from qatrack.qa.tests import utils


class TestOneSidedVerdicts(TestCase):
    """Verdict matrix for BoundingType = 1 (task 1.2)."""

    def test_lower_bound_fail_is_action(self):
        # the gamma/DTA pass-rate case: 83.9% against a 90% fail threshold
        assert (
            _compute_pass_fail(
                83.9, None, 95.0, 90.0, False, bounding_type=1, limit_tendency=1
            )
            == "action"
        )

    def test_lower_bound_warning_is_tolerance(self):
        assert (
            _compute_pass_fail(
                92.0, None, 95.0, 90.0, False, bounding_type=1, limit_tendency=1
            )
            == "tolerance"
        )

    def test_lower_bound_boundaries(self):
        # at FailOn -> tolerance (spec: at-or-above FailOn, below WarnOn)
        assert (
            _compute_pass_fail(
                90.0, None, 95.0, 90.0, False, bounding_type=1, limit_tendency=1
            )
            == "tolerance"
        )
        # at WarnOn -> ok (spec: at-or-above WarnOn)
        assert (
            _compute_pass_fail(
                95.0, None, 95.0, 90.0, False, bounding_type=1, limit_tendency=1
            )
            == "ok"
        )
        assert (
            _compute_pass_fail(
                96.0, None, 95.0, 90.0, False, bounding_type=1, limit_tendency=1
            )
            == "ok"
        )

    def test_upper_bound_warning_is_tolerance(self):
        # reading std-dev: warn ceiling 1.0, fail ceiling 2.0
        assert (
            _compute_pass_fail(
                0.9, None, 1.0, 2.0, False, bounding_type=1, limit_tendency=2
            )
            == "ok"
        )
        assert (
            _compute_pass_fail(
                1.0, None, 1.0, 2.0, False, bounding_type=1, limit_tendency=2
            )
            == "ok"
        )
        assert (
            _compute_pass_fail(
                1.5, None, 1.0, 2.0, False, bounding_type=1, limit_tendency=2
            )
            == "tolerance"
        )
        assert (
            _compute_pass_fail(
                2.0, None, 1.0, 2.0, False, bounding_type=1, limit_tendency=2
            )
            == "tolerance"
        )
        assert (
            _compute_pass_fail(
                2.1, None, 1.0, 2.0, False, bounding_type=1, limit_tendency=2
            )
            == "action"
        )

    def test_equal_warn_and_fail_leave_no_warning_range(self):
        assert (
            _compute_pass_fail(
                89.9, None, 90.0, 90.0, False, bounding_type=1, limit_tendency=1
            )
            == "action"
        )
        assert (
            _compute_pass_fail(
                90.0, None, 90.0, 90.0, False, bounding_type=1, limit_tendency=1
            )
            == "ok"
        )

    def test_expected_not_required_for_one_sided(self):
        # Expected present or absent must not change the one-sided verdict
        with_expected = _compute_pass_fail(
            83.9, 100.0, 95.0, 90.0, False, bounding_type=1, limit_tendency=1
        )
        without_expected = _compute_pass_fail(
            83.9, None, 95.0, 90.0, False, bounding_type=1, limit_tendency=1
        )
        assert with_expected == without_expected == "action"

    def test_relative_one_sided_is_guarded(self):
        with self.assertLogs("qatrack.myqa_import", level="WARNING"):
            verdict = _compute_pass_fail(
                50.0, None, 0.95, 0.90, True, bounding_type=1, limit_tendency=1
            )
        assert verdict == "no_tol"

    def test_one_sided_missing_thresholds_is_no_tol(self):
        assert (
            _compute_pass_fail(
                50.0, None, None, 90.0, False, bounding_type=1, limit_tendency=1
            )
            == "no_tol"
        )
        assert (
            _compute_pass_fail(
                50.0, None, 95.0, None, False, bounding_type=1, limit_tendency=2
            )
            == "no_tol"
        )

    def test_unknown_tendency_is_no_tol(self):
        assert (
            _compute_pass_fail(
                50.0, None, 95.0, 90.0, False, bounding_type=1, limit_tendency=0
            )
            == "no_tol"
        )

    def test_symmetric_cases_unchanged(self):
        # no kwargs == explicit two-sided: the pre-existing behaviour
        cases = [
            ((101.0, 100.0, 1.5, 2.5, False), "ok"),
            ((102.5, 100.0, 1.5, 2.5, False), "tolerance"),  # on the action border
            ((102.4, 100.0, 1.5, 2.5, False), "tolerance"),
            ((103.0, 100.0, 1.5, 2.5, False), "action"),
            ((101.5, 100.0, 0.015, 0.025, True), "ok"),  # relative: 1.5% on warn border
            ((102.0, 100.0, 0.015, 0.025, True), "tolerance"),
            ((104.0, 100.0, 0.015, 0.025, True), "action"),
            ((1.0, 0.0, 0.015, 0.025, True), "no_tol"),  # relative, zero expected
            ((1.0, None, 0.015, 0.025, False), "no_tol"),  # missing expected
            ((None, 100.0, 1.5, 2.5, False), "no_tol"),  # missing value
        ]
        for (value, expected, warn, fail, relative), want in cases:
            assert _compute_pass_fail(value, expected, warn, fail, relative) == want
            assert (
                _compute_pass_fail(
                    value,
                    expected,
                    warn,
                    fail,
                    relative,
                    bounding_type=2,
                    limit_tendency=0,
                )
                == want
            )

    def test_null_bounding_fields_default_symmetric(self):
        # a row whose BoundingType/LimitTendency came back NULL (older myQA
        # rows / other extractors) keeps the symmetric evaluation
        assert (
            _compute_pass_fail(
                103.0, 100.0, 1.5, 2.5, False, bounding_type=None, limit_tendency=None
            )
            == "action"
        )
        assert (
            _compute_pass_fail(
                101.0, 100.0, 1.5, 2.5, False, bounding_type=None, limit_tendency=None
            )
            == "ok"
        )


class TestExtractNumericBounding(TestCase):
    """extract_numeric exposes BoundingType/LimitTendency (task 1.1)."""

    def test_exposes_bounding_fields(self):
        row = {
            "Name": "Gamma Pass Rate",
            "Actual": 83.9,
            "State": 40,
            "test_step": None,
            "Expected": None,
            "WarnOn": 95.0,
            "FailOn": 90.0,
            "IsRelative": False,
            "BoundingType": 1,
            "LimitTendency": 1,
        }
        with mock.patch("qatrack.myqa_import._fetchall", return_value=[row]):
            results = extract_numeric(mock.MagicMock(), "exec-1")
        info = results["Gamma Pass Rate"]
        assert info["bounding_type"] == 1
        assert info["limit_tendency"] == 1
        # symmetric row keeps its shape
        row["BoundingType"], row["LimitTendency"] = 2, 0
        with mock.patch("qatrack.myqa_import._fetchall", return_value=[row]):
            results = extract_numeric(mock.MagicMock(), "exec-2")
        assert results["Gamma Pass Rate"]["bounding_type"] == 2


class TestOneSidedBands(TestCase):
    """One-sided QATrack tolerance bands mirror the verdict (task 1.3)."""

    def setUp(self):
        self.user = User.objects.create(username="onesided", password="x")

    def test_lower_bound_band_shape_with_expected(self):
        # the spec scenario: reference 0.9, warn 0.95, fail 0.9
        tol = _get_or_create_tolerance(
            0.95,
            0.9,
            False,
            self.user,
            bounding_type=1,
            limit_tendency=1,
            expected=0.9,
        )
        assert tol is not None
        assert tol.type == "absolute"
        assert tol.tol_low == 0.05
        assert tol.act_low == 0.0
        assert tol.tol_high is None
        assert tol.act_high is None

    def test_lower_bound_band_shape_without_expected(self):
        # reference falls back to WarnOn: tol_low = 0, act_low = fail - warn
        tol = _get_or_create_tolerance(
            0.95, 0.9, False, self.user, bounding_type=1, limit_tendency=1
        )
        assert tol.tol_low == 0.0
        assert tol.act_low == -0.05
        assert tol.tol_high is None and tol.act_high is None

    def test_upper_bound_band_shape_with_expected(self):
        tol = _get_or_create_tolerance(
            1.0,
            2.0,
            False,
            self.user,
            bounding_type=1,
            limit_tendency=2,
            expected=0.5,
        )
        assert tol.tol_high == 0.5
        assert tol.act_high == 1.5
        assert tol.tol_low is None and tol.act_low is None

    def test_upper_bound_band_shape_without_expected(self):
        tol = _get_or_create_tolerance(
            1.0, 2.0, False, self.user, bounding_type=1, limit_tendency=2
        )
        assert tol.tol_high == 0.0
        assert tol.act_high == 1.0
        assert tol.tol_low is None and tol.act_low is None

    def test_exact_match_lookup_reuses_rows(self):
        first = _get_or_create_tolerance(
            0.95,
            0.9,
            False,
            self.user,
            bounding_type=1,
            limit_tendency=1,
            expected=0.9,
        )
        second = _get_or_create_tolerance(
            0.95,
            0.9,
            False,
            self.user,
            bounding_type=1,
            limit_tendency=1,
            expected=0.9,
        )
        assert first.id == second.id

    def test_one_sided_and_symmetric_rows_are_distinct(self):
        symmetric = _get_or_create_tolerance(0.95, 0.9, False, self.user)
        one_sided = _get_or_create_tolerance(
            0.95, 0.9, False, self.user, bounding_type=1, limit_tendency=1
        )
        assert symmetric.id != one_sided.id
        assert symmetric.act_low == -0.9 and one_sided.tol_high is None

    def test_relative_one_sided_creates_no_band(self):
        assert (
            _get_or_create_tolerance(
                0.95, 0.9, True, self.user, bounding_type=1, limit_tendency=1
            )
            is None
        )

    def _qatrack_pass_fail(self, tol, ref_value, value):
        """Evaluate a value through QATrack+'s own tolerance logic."""
        reference = utils.create_reference(value=ref_value)
        test = utils.create_test()
        uti = utils.create_unit_test_info(test=test, tol=tol, ref=reference)
        tli = utils.create_test_list_instance(unit_test_collection=None)
        ti = utils.create_test_instance(
            tli, unit_test_info=uti, value=value, status=utils.create_status()
        )
        ti.reference = reference
        ti.tolerance = tol
        ti.calculate_pass_fail()
        return ti.pass_fail

    def test_qatrack_evaluation_reproduces_the_import_verdict(self):
        """The spec scenario: any value through QATrack's tolerance logic
        splits ok/tolerance/action exactly as myQA does."""
        tol = _get_or_create_tolerance(
            0.95,
            0.9,
            False,
            self.user,
            bounding_type=1,
            limit_tendency=1,
            expected=0.9,
        )
        # myQA: <0.90 action, 0.90-0.95 tolerance, >=0.95 ok
        assert self._qatrack_pass_fail(tol, 0.9, 0.85) == "action"
        assert self._qatrack_pass_fail(tol, 0.9, 0.90) == "tolerance"
        assert self._qatrack_pass_fail(tol, 0.9, 0.92) == "tolerance"
        assert self._qatrack_pass_fail(tol, 0.9, 0.95) == "ok"
        assert self._qatrack_pass_fail(tol, 0.9, 0.99) == "ok"

    def test_qatrack_evaluation_upper_bound(self):
        tol = _get_or_create_tolerance(
            1.0, 2.0, False, self.user, bounding_type=1, limit_tendency=2
        )
        assert self._qatrack_pass_fail(tol, 1.0, 0.9) == "ok"
        assert self._qatrack_pass_fail(tol, 1.0, 1.5) == "tolerance"
        assert self._qatrack_pass_fail(tol, 1.0, 2.5) == "action"


class TestSessionImportOneSided(TestCase):
    """import_session wires the one-sided fields end to end (task 1.4)."""

    def setUp(self):
        self.user = User.objects.create(username="importer", password="x")
        self.taskname = "Dosimetry - Monthly QA"
        self.list_slug = slugify_name(self.taskname)

        # review statuses
        self.approved, _ = models.TestInstanceStatus.objects.get_or_create(
            slug="approved",
            defaults={"name": "Approved", "requires_review": False},
        )
        self.action_status, _ = models.TestInstanceStatus.objects.get_or_create(
            slug="action_status",
            defaults={"name": "Action", "requires_review": True},
        )
        self.default_status, _ = models.TestInstanceStatus.objects.get_or_create(
            slug="unreviewed",
            defaults={
                "name": "Unreviewed",
                "requires_review": True,
                "is_default": True,
            },
        )

        # Default-style AutoReviewRuleSet: ok/tolerance/no_tol/not_done auto-
        # approve; action keeps requiring review
        ruleset = models.AutoReviewRuleSet.objects.create(
            name="default", is_default=True
        )
        for pf in ("ok", "tolerance", "no_tol", "not_done", "action"):
            rule = models.AutoReviewRule.objects.create(
                pass_fail=pf,
                status=self.action_status if pf == "action" else self.approved,
            )
            ruleset.rules.add(rule)

        # list + tests (slug == name via create_test)
        self.test_list = models.TestList.objects.create(
            name=self.taskname,
            slug=self.list_slug,
            created_by=self.user,
            modified_by=self.user,
        )
        self.gamma = utils.create_test(name="gamma_pass_rate")
        utils.create_test_list_membership(self.test_list, self.gamma)
        self.taskid_test = utils.create_test(name=f"{self.list_slug}_taskid")
        utils.create_test_list_membership(self.test_list, self.taskid_test)

        self.unit = utils.create_unit(number=1)
        self.utc = utils.create_unit_test_collection(
            unit=self.unit, test_collection=self.test_list
        )
        # UTC creation auto-creates active UTIs for the list's tests

    def _results(self):
        return {
            "Gamma Pass Rate": {
                "value": 83.9,
                "state": 40,
                "expected": None,
                "warn": 95.0,
                "fail": 90.0,
                "relative": False,
                "bounding_type": 1,
                "limit_tendency": 1,
            },
        }

    def _import(self):
        with mock.patch(
            "qatrack.myqa_import.extract_all_types", return_value=self._results()
        ):
            return import_session(
                mock.MagicMock(),
                self.taskname,
                {
                    "task_execution_id": "exec-onesided-1",
                    "reference_date": timezone.now() - datetime.timedelta(days=1),
                    "finishing_date": None,
                    "task_name": self.taskname,
                    "unit_number": 1,
                    "linac_name": "LA1",
                },
                self.user,
                self.default_status,
                {
                    "approved": self.approved,
                    "unreviewed": self.default_status,
                    "skipped": self.default_status,
                },
                {},
            )

    def test_one_sided_session_import(self):
        out = self._import()
        assert out["status"] == "imported", out

        gamma_ti = models.TestInstance.objects.get(unit_test_info__test=self.gamma)
        # verdict follows the bound, not a flattened symmetric band
        assert gamma_ti.pass_fail == "action"
        assert gamma_ti.value == 83.9

        # tolerance snapshot is the one-sided band
        tol = gamma_ti.tolerance
        assert tol.tol_high is None and tol.act_high is None
        assert tol.tol_low == 0.0
        assert tol.act_low == -5.0

        # reference falls back to WarnOn (Expected absent)
        assert gamma_ti.reference is not None
        assert gamma_ti.reference.value == 95.0

        # the UTI picked up the band + reference
        uti = models.UnitTestInfo.objects.get(unit=self.unit, test=self.gamma)
        assert uti.tolerance_id == tol.id
        assert uti.reference_id == gamma_ti.reference.id

        # an action instance keeps its TLI unreviewed
        tli = gamma_ti.test_list_instance
        tli.refresh_from_db()
        assert tli.all_reviewed is False
        assert gamma_ti.status_id == self.action_status.id

        # the taskid metadata instance is approved as usual
        taskid_ti = models.TestInstance.objects.get(
            unit_test_info__test=self.taskid_test
        )
        assert taskid_ti.string_value == "exec-onesided-1"


@override_settings(QA_REPORTS_OUT_DIR=tempfile.mkdtemp())
class TestFixMyqaOnesided(TestCase):
    """fix_myqa_onesided command (task 1.6): dry-run writes nothing, apply
    corrects verdicts + review state, a second apply reports zero changes."""

    def setUp(self):
        from django.utils import timezone as tz

        self.tz = tz
        self.user = User.objects.create(username="fixer", password="x")
        self.taskname = "Whatever"
        self.list_slug = "whatever"

        self.approved, _ = models.TestInstanceStatus.objects.get_or_create(
            slug="approved",
            defaults={"name": "Approved", "requires_review": False},
        )
        self.action_status, _ = models.TestInstanceStatus.objects.get_or_create(
            slug="action_status",
            defaults={"name": "Action", "requires_review": True},
        )
        self.default_status, _ = models.TestInstanceStatus.objects.get_or_create(
            slug="unreviewed",
            defaults={
                "name": "Unreviewed",
                "requires_review": True,
                "is_default": True,
            },
        )

        ruleset = models.AutoReviewRuleSet.objects.create(
            name="default", is_default=True
        )
        for pf in ("ok", "tolerance", "no_tol", "not_done", "action"):
            rule = models.AutoReviewRule.objects.create(
                pass_fail=pf,
                status=self.action_status if pf == "action" else self.approved,
            )
            ruleset.rules.add(rule)

        self.test_list = models.TestList.objects.create(
            name=self.taskname,
            slug=self.list_slug,
            created_by=self.user,
            modified_by=self.user,
        )
        self.gamma = utils.create_test(name="gamma_pass_rate")
        utils.create_test_list_membership(self.test_list, self.gamma)
        self.taskid_test = utils.create_test(name="whatever_taskid")
        utils.create_test_list_membership(self.test_list, self.taskid_test)

        self.unit = utils.create_unit(number=1)
        self.utc = utils.create_unit_test_collection(
            unit=self.unit, test_collection=self.test_list
        )
        self.tli = utils.create_test_list_instance(
            unit_test_collection=self.utc,
            work_completed=tz.now() - datetime.timedelta(days=30),
        )

        gamma_uti = models.UnitTestInfo.objects.get(unit=self.unit, test=self.gamma)
        self.gamma_ti = utils.create_test_instance(
            self.tli,
            unit_test_info=gamma_uti,
            value=83.9,
            status=self.default_status,
            work_completed=self.tli.work_completed,
        )
        self.gamma_ti.pass_fail = "no_tol"  # the pre-fix flattening state
        self.gamma_ti.save()

        taskid_uti = models.UnitTestInfo.objects.get(
            unit=self.unit, test=self.taskid_test
        )
        self.taskid_ti = utils.create_test_instance(
            self.tli,
            unit_test_info=taskid_uti,
            value=None,
            status=self.approved,
            work_completed=self.tli.work_completed,
        )
        self.taskid_ti.string_value = "exec-1"
        self.taskid_ti.save()

        self.extract = {
            "Gamma Pass Rate": {
                "value": 83.9,
                "state": 40,
                "expected": None,
                "warn": 95.0,
                "fail": 90.0,
                "relative": False,
                "bounding_type": 1,
                "limit_tendency": 1,
            },
        }

    def _patches(self, extract=None):
        conn = mock.MagicMock()

        def fake_extract(conn_, exec_id, multi_flags=None):
            assert exec_id == "exec-1"  # per-session limits via the stored taskid
            return extract or self.extract

        return (
            mock.patch(
                "qatrack.qa.management.commands.fix_myqa_onesided.get_connection",
                return_value=conn,
            ),
            mock.patch(
                "qatrack.qa.management.commands.fix_myqa_onesided.discover_onesided_pairs",
                return_value={
                    self.taskname: {
                        "Gamma Pass Rate": {
                            "limit_tendency": 1,
                            "warn": 95.0,
                            "fail": 90.0,
                            "relative": False,
                        }
                    }
                },
            ),
            mock.patch(
                "qatrack.qa.management.commands.fix_myqa_onesided.compute_multi_flags",
                return_value={"Numeric": False},
            ),
            mock.patch(
                "qatrack.qa.management.commands.fix_myqa_onesided.extract_all_types",
                side_effect=fake_extract,
            ),
        )

    def _run(self, *args):
        out = StringIO()
        call_command("fix_myqa_onesided", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_lists_without_writing(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2], patches[3]:
            text = self._run()
        assert "DRY-RUN" in text
        assert "verdict no_tol -> action" in text
        self.gamma_ti.refresh_from_db()
        assert self.gamma_ti.pass_fail == "no_tol"  # nothing written
        assert self.gamma_ti.tolerance is None
        assert self.gamma_ti.reference is None
        self.tli.refresh_from_db()
        assert self.tli.all_reviewed is False

    def test_apply_corrects_verdicts_and_review_state(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2], patches[3]:
            text = self._run("--apply")
        assert "APPLY" in text and "verdict_changes=1" in text
        self.gamma_ti.refresh_from_db()
        assert self.gamma_ti.pass_fail == "action"
        assert self.gamma_ti.tolerance is not None
        assert self.gamma_ti.tolerance.tol_high is None  # one-sided band
        assert self.gamma_ti.tolerance.tol_low == 0.0
        assert self.gamma_ti.reference is not None
        assert self.gamma_ti.reference.value == 95.0  # WarnOn fallback
        # review state followed the corrected verdict: review-required status
        assert self.gamma_ti.status_id == self.action_status.id
        self.tli.refresh_from_db()
        assert self.tli.all_reviewed is False

    def test_second_apply_reports_zero_changes(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2], patches[3]:
            self._run("--apply")
        with patches[0], patches[1], patches[2], patches[3]:
            text = self._run("--apply")
        assert "verdict_changes=0" in text
        assert "snapshot_updates=0" in text
        assert "already_correct=1" in text

    def test_passing_session_stays_fully_reviewed(self):
        """A session whose corrected verdict is still ok keeps its reviewed
        TLI reviewed (auto-review re-approves it)."""
        self.gamma_ti.value = 97.0  # stored reading inside the bound
        self.gamma_ti.pass_fail = "ok"  # old importer recorded ok (flattened)
        self.gamma_ti.save(calculate_pass_fail=False)
        self.tli.all_reviewed = True
        self.tli.save(update_fields=["all_reviewed"])
        patches = self._patches()
        with patches[0], patches[1], patches[2], patches[3]:
            text = self._run("--apply")
        assert "verdict_changes=0" in text  # ok -> ok, no verdict change
        assert "snapshot_updates=2" in text  # band + reference snapshots added
        self.gamma_ti.refresh_from_db()
        assert self.gamma_ti.pass_fail == "ok"
        assert self.gamma_ti.tolerance.tol_low == 0.0
        self.tli.refresh_from_db()
        assert self.tli.all_reviewed is True
