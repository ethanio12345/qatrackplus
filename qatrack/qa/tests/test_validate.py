"""Tests for the myqa_validate diff command (Change C).

The command compares QATrack+ state to myQA source-of-truth. Tests mock
the myQA connection and use fixture QATrack+ data to verify each scenario:

- session-count mismatch
- per-condition value mismatch
- valueless_skip vs genuine_drop distinction
- JSON output schema
"""

import json
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase


def _mock_myqa_session(exec_id, ref_date, device_name="Linac1"):
    """Build a session dict matching what query_sessions returns."""
    return {
        "task_execution_id": exec_id,
        "reference_date": ref_date,
        "finishing_date": ref_date,
        "task_name": "Whatever",
        "unit_number": 1,
        "linac_name": device_name,
    }


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *args, **kwargs):
        pass

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    """Fake myQA connection. Returns canned data from extract_all_types."""

    def __init__(self, extract_results: dict[str, dict]):
        """``extract_results`` maps exec_id → results dict."""
        self._extract = extract_results
        self.closed = False

    def cursor(self, as_dict=False):
        # Used by compute_multi_flags (returns empty — no multi test steps)
        return _FakeCursor([])

    def close(self):
        self.closed = True


class TestMyqaValidate(TestCase):
    """Tests for the diff command. We mock at the import boundary
    (get_connection, query_sessions, extract_all_types, duplicate_check)
    rather than constructing a full myQA fixture."""

    def _sessions(self, sessions):
        """Patch the myQA query layer to return the given session list."""
        return mock.patch(
            "qatrack.qa.management.commands.myqa_validate.query_sessions",
            return_value=sessions,
        )

    def _extract(self, mapping):
        """Patch extract_all_types to return mapping[exec_id]."""

        def fake_extract(conn, exec_id, multi_flags=None):
            return mapping.get(exec_id, {})

        return mock.patch(
            "qatrack.qa.management.commands.myqa_validate.extract_all_types",
            side_effect=fake_extract,
        )

    def _dup(self, dup_exec_ids: set[str]):
        """Patch duplicate_check to return True for the given exec_ids."""

        def fake_dup(taskname, exec_id, unit_number):
            return exec_id in dup_exec_ids

        return mock.patch(
            "qatrack.qa.management.commands.myqa_validate.duplicate_check",
            side_effect=fake_dup,
        )

    def _conn(self):
        return mock.patch(
            "qatrack.qa.management.commands.myqa_validate.get_connection",
            return_value=_FakeConn({}),
        )

    def _tasknames(self, tns):
        # discover_tasknames is imported locally inside _recent_tasknames,
        # so patch it at the source module.
        return mock.patch("qatrack.myqa_import.discover_tasknames", return_value=tns)

    def test_no_sessions_emits_nothing(self):
        with self._conn(), self._sessions([]), self._tasknames(["Whatever"]):
            out = StringIO()
            call_command("myqa_validate", "--days", "30", stdout=out)
        # No TestLists printed
        assert "Summary: 0 pass" in out.getvalue()

    def test_valueless_skip_categorised_correctly(self):
        """A session with no non-null values is valueless_skip, not genuine_drop."""
        from datetime import datetime, timedelta

        ref_date = datetime.now() - timedelta(days=1)
        sessions = [_mock_myqa_session("val-1", ref_date)]
        extract = {
            "val-1": {"condition_a": {"value": None}, "condition_b": {"value": None}}
        }
        with (
            self._conn(),
            self._sessions(sessions),
            self._extract(extract),
            self._dup(set()),
            self._tasknames(["Whatever"]),
        ):
            out = StringIO()
            call_command("myqa_validate", "--days", "30", "--summary-only", stdout=out)
        text = out.getvalue()
        assert "valueless-skip" in text
        assert "1 valueless-skip" in text
        assert "0 genuine-drop" in text

    def test_genuine_drop_categorised_correctly(self):
        """A session with at least one non-null value but no TLI is genuine_drop."""
        from datetime import datetime, timedelta

        ref_date = datetime.now() - timedelta(days=1)
        sessions = [_mock_myqa_session("drop-1", ref_date)]
        extract = {"drop-1": {"condition_a": {"value": 1.234}}}
        with (
            self._conn(),
            self._sessions(sessions),
            self._extract(extract),
            self._dup(set()),
            self._tasknames(["Whatever"]),
        ):
            out = StringIO()
            call_command("myqa_validate", "--days", "30", "--summary-only", stdout=out)
        text = out.getvalue()
        assert "1 genuine-drop" in text
        assert "needs review" in text.lower()

    def test_imported_session_not_flagged(self):
        """A session that duplicate_check says is imported is neither
        valueless nor drop."""
        from datetime import datetime, timedelta

        ref_date = datetime.now() - timedelta(days=1)
        sessions = [_mock_myqa_session("imp-1", ref_date)]
        extract = {"imp-1": {"condition_a": {"value": 1.0}}}
        with (
            self._conn(),
            self._sessions(sessions),
            self._extract(extract),
            self._dup({"imp-1"}),
            self._tasknames(["Whatever"]),
        ):
            out = StringIO()
            call_command(
                "myqa_validate", "--days", "30", "--summary-only", "--json", stdout=out
            )
        payload = json.loads(out.getvalue())
        # No testlists should be reported (session imported → no TLI to validate against)
        # OR if reported, status should be "pass" with zero valueless/drop
        for tl in payload["testlists"]:
            sess = tl["sessions"]
            assert sess["valueless_skip"] == 0
            assert sess["genuine_drop"] == 0
            assert tl["status"] == "pass"

    def test_json_output_structure(self):
        from datetime import datetime, timedelta

        ref_date = datetime.now() - timedelta(days=1)
        sessions = [_mock_myqa_session("v-1", ref_date)]
        extract = {"v-1": {}}
        with (
            self._conn(),
            self._sessions(sessions),
            self._extract(extract),
            self._dup(set()),
            self._tasknames(["Whatever"]),
        ):
            out = StringIO()
            call_command(
                "myqa_validate", "--days", "30", "--summary-only", "--json", stdout=out
            )
        payload = json.loads(out.getvalue())
        assert "window_days" in payload
        assert payload["window_days"] == 30
        assert "summary" in payload
        assert "testlists" in payload
        assert isinstance(payload["testlists"], list)
        # If any testlist reported, has the stable schema
        for tl in payload["testlists"]:
            assert "taskname" in tl
            assert "unit_number" in tl
            assert "status" in tl
            assert "sessions" in tl
            sess = tl["sessions"]
            for k in (
                "myqa_in_window",
                "qatrack_in_window",
                "missing",
                "valueless_skip",
                "genuine_drop",
            ):
                assert k in sess, f"missing key {k}"

    def test_filter_by_task_name(self):
        """--task-name limits the validation to one TaskName."""
        from datetime import datetime, timedelta

        ref_date = datetime.now() - timedelta(days=1)
        sessions = [_mock_myqa_session("v-1", ref_date)]
        with (
            self._conn(),
            self._sessions(sessions),
            self._extract({}),
            self._dup(set()),
        ):
            # No discover_tasknames patch — command shouldn't call it when --task-name passed
            out = StringIO()
            call_command(
                "myqa_validate",
                "--task-name",
                "Whatever",
                "--days",
                "30",
                "--summary-only",
                stdout=out,
            )
        # Should run without error
        assert "Summary" in out.getvalue()


class TestSessionFidelityOneSided(TestCase):
    """One-sided threshold comparison in _session_fidelity (task 1.5): the
    bounded side is compared (WarnOn against tol_low/tol_high, FailOn against
    act_low/act_high); a missing or disagreeing band is a tolerance diff, and
    symmetric conditions behave exactly as before."""

    def setUp(self):
        from django.contrib.auth.models import User

        from qatrack.myqa_import import _get_or_create_tolerance
        from qatrack.qa import models
        from qatrack.qa.tests import utils

        self.user = User.objects.create(username="validator", password="x")
        self.models = models
        self.utils = utils
        self.tol_factory = _get_or_create_tolerance

        self.test_list = models.TestList.objects.create(
            name="Whatever",
            slug="whatever",
            created_by=self.user,
            modified_by=self.user,
        )
        self.test = utils.create_test(name="gamma_pass_rate")
        utils.create_test_list_membership(self.test_list, self.test)
        self.unit = utils.create_unit(number=1)
        self.utc = utils.create_unit_test_collection(
            unit=self.unit, test_collection=self.test_list
        )
        self.tli = utils.create_test_list_instance(unit_test_collection=self.utc)

    def _setup_ti(self, tol, ref_value):
        uti = self.models.UnitTestInfo.objects.get(unit=self.unit, test=self.test)
        ti = self.utils.create_test_instance(
            self.tli,
            unit_test_info=uti,
            value=83.9,
            status=self.utils.create_status(),
        )
        ti.tolerance = tol
        ti.reference = self.models.Reference.objects.create(
            type="absolute",
            value=ref_value,
            name="ref",
            created_by=self.user,
            modified_by=self.user,
        )
        ti.save()
        return ti

    def _fidelity(self, info):
        from unittest import mock

        from qatrack.qa.management.commands.myqa_validate import _session_fidelity

        with mock.patch(
            "qatrack.qa.management.commands.myqa_validate.extract_all_types",
            return_value={"Gamma Pass Rate": info},
        ):
            return _session_fidelity(
                mock.MagicMock(),
                "Whatever",
                {"task_execution_id": "exec-1"},
                {},
                self.tli,
            )

    def _lower_bound_info(self, warn=0.95, fail=0.9):
        return {
            "value": 83.9,
            "state": 40,
            "expected": None,
            "warn": warn,
            "fail": fail,
            "relative": False,
            "bounding_type": 1,
            "limit_tendency": 1,
        }

    def test_one_sided_match_is_quiet(self):
        """A one-sided band agreeing with myQA on the bounded side -> no diff."""
        tol = self.tol_factory(
            0.95, 0.9, False, self.user, bounding_type=1, limit_tendency=1
        )
        # no Expected -> the band's reference is WarnOn 0.95 (tol_low 0.0)
        self._setup_ti(tol, 0.95)
        result = self._fidelity(self._lower_bound_info())
        assert result["tolerance_diffs"] == []
        assert result["conditions_match"] is True

    def test_one_sided_fail_drift_detected(self):
        """FailOn drifting in myQA is reported against the bounded action side."""
        tol = self.tol_factory(
            0.95, 0.9, False, self.user, bounding_type=1, limit_tendency=1
        )
        self._setup_ti(tol, 0.95)
        result = self._fidelity(self._lower_bound_info(fail=0.89))
        diffs = result["tolerance_diffs"]
        assert len(diffs) == 1
        assert diffs[0]["myqa_fail"] == 0.89
        assert diffs[0]["qatrack_fail"] == 0.9

    def test_one_sided_warn_drift_detected(self):
        tol = self.tol_factory(
            0.95, 0.9, False, self.user, bounding_type=1, limit_tendency=1
        )
        self._setup_ti(tol, 0.95)
        result = self._fidelity(self._lower_bound_info(warn=0.94))
        diffs = result["tolerance_diffs"]
        assert len(diffs) == 1
        assert diffs[0]["myqa_warn"] == 0.94
        assert diffs[0]["qatrack_warn"] == 0.95

    def test_missing_bounded_side_is_a_diff(self):
        """A symmetric band stored on a one-sided condition (open side None on
        the wrong axis) is reported, not silently skipped."""
        # give the condition a band whose LOW side is missing (upper-shaped)
        tol = self.tol_factory(
            1.0, 2.0, False, self.user, bounding_type=1, limit_tendency=2
        )
        self._setup_ti(tol, 1.0)
        result = self._fidelity(self._lower_bound_info())
        diffs = result["tolerance_diffs"]
        assert any(d.get("reason") == "bounded tolerance side missing" for d in diffs)
        assert any(d.get("reason") == "bounded action side missing" for d in diffs)

    def test_missing_band_or_reference_is_a_diff(self):
        tol = self.tol_factory(
            0.95, 0.9, False, self.user, bounding_type=1, limit_tendency=1
        )
        ti = self._setup_ti(tol, 0.9)
        ti.tolerance = None
        ti.save()
        result = self._fidelity(self._lower_bound_info())
        assert any(
            d.get("reason", "").startswith("one-sided band missing")
            for d in result["tolerance_diffs"]
        )

    def test_upper_bound_match_and_mismatch(self):
        tol = self.tol_factory(
            1.0, 2.0, False, self.user, bounding_type=1, limit_tendency=2
        )
        self._setup_ti(tol, 1.0)  # no Expected -> reference = WarnOn 1.0
        info = {
            "value": 1.4,
            "state": 40,
            "expected": None,
            "warn": 1.0,
            "fail": 2.0,
            "relative": False,
            "bounding_type": 1,
            "limit_tendency": 2,
        }
        assert self._fidelity(info)["tolerance_diffs"] == []
        info["fail"] = 2.2
        diffs = self._fidelity(info)["tolerance_diffs"]
        assert len(diffs) == 1
        assert diffs[0]["myqa_fail"] == 2.2
        assert diffs[0]["qatrack_fail"] == 2.0

    def test_symmetric_comparison_unchanged(self):
        """Without BoundingType the high-side comparison behaves as before."""
        tol = self.tol_factory(1.5, 2.5, False, self.user)  # symmetric absolute
        self._setup_ti(tol, 100.0)
        info = {
            "value": 101.0,
            "state": 40,
            "expected": 100.0,
            "warn": 1.5,
            "fail": 2.5,
            "relative": False,
        }
        assert self._fidelity(info)["tolerance_diffs"] == []
        info["fail"] = 3.0
        diffs = self._fidelity(info)["tolerance_diffs"]
        assert len(diffs) == 1
        assert diffs[0]["myqa_fail"] == 3.0
        assert diffs[0]["qatrack_fail"] == 2.5

    def test_relative_one_sided_skipped(self):
        """Relative one-sided conditions carry no band by design -> skipped."""
        info = {
            "value": 50.0,
            "state": 40,
            "expected": None,
            "warn": 0.95,
            "fail": 0.9,
            "relative": True,
            "bounding_type": 1,
            "limit_tendency": 1,
        }
        result = self._fidelity(info)
        assert result["tolerance_diffs"] == []
