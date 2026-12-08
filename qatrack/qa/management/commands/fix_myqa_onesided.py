"""Re-evaluate historical one-sided myQA instances (task 1.6, design D5).

The pre-fix importer flattened myQA one-sided conditions (``BoundingType =
1`` — gamma/DTA pass rates, EDW relative dosimetry, chamber reading
std-dev) into symmetric bands or dropped them as ``no_tol``, so myQA-recorded
warnings and failures imported as "ok". This command re-evaluates the stored
TestInstances of every affected one-sided condition against their OWN source
execution (via the session's stored ``{list}_taskid`` TestInstance, so
per-session limit drift is honoured rather than applying task-level latest
limits), updates each instance's verdict / tolerance / reference snapshot and
re-runs the TLI auto-review so review state follows the corrected verdicts.

DRY-RUN BY DEFAULT: without ``--apply`` nothing is written — every verdict
and snapshot change is listed. ``--apply`` writes; a second ``--apply`` is a
no-op (idempotent). History is never deleted or skipped: relative one-sided
conditions are re-verdicted to ``no_tol`` (their mis-shaped symmetric band is
left in place and reported in the log). A full change list is written to
``pdf/fix_myqa_onesided_<stamp>.log``.

Read-only against myQA (SELECT only), as everywhere in this project.
"""

import datetime
import os

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from qatrack.myqa_import import (
    _NUMERIC_FROM,
    BOUNDING_ONE_SIDED,
    TENDENCY_LOWER,
    _compute_pass_fail,
    _fetchall,
    _get_or_create_reference,
    _get_or_create_tolerance,
    compute_multi_flags,
    extract_all_types,
    get_connection,
    slugify_name,
)
from qatrack.qa import models as qa_models
from qatrack.qa.utils import get_internal_user
from qatrack.reports.qa_archive import default_out_dir

#: placeholder myQA thresholds that must not be treated as real limits
SENTINEL_THRESHOLDS = (0.0, 1e5, 1e9)

DISCOVER_SQL = f"""
SELECT DISTINCT te.TaskName, tcne.Name, tcne.LimitTendency,
       tcne.WarnOn, tcne.FailOn, tcne.IsRelative
{_NUMERIC_FROM}
WHERE tcne.BoundingType = 1
  AND tcne.WarnOn IS NOT NULL
  AND tcne.FailOn IS NOT NULL
ORDER BY te.TaskName, tcne.Name
"""


def _is_sentinel(value):
    return value is None or any(
        abs(float(value) - s) < 1e-9 for s in SENTINEL_THRESHOLDS
    )


def discover_onesided_pairs(conn):
    """Affected ``(TaskName, condition_name)`` pairs from myQA.

    Numeric conditions with ``BoundingType = 1`` whose thresholds are real
    (the sentinel placeholder values 0 / 1e5 / 1e9 are excluded). Returns
    ``{taskname: {condition_name: info_dict}}``.
    """
    rows = _fetchall(conn, DISCOVER_SQL, ())
    pairs: dict[str, dict[str, dict]] = {}
    for row in rows:
        taskname = row.get("TaskName")
        name = row.get("Name")
        if not taskname or not name:
            continue
        warn, fail = row.get("WarnOn"), row.get("FailOn")
        if _is_sentinel(warn) or _is_sentinel(fail):
            continue
        pairs.setdefault(taskname, {})[name] = {
            "limit_tendency": row.get("LimitTendency"),
            "warn": warn,
            "fail": fail,
            "relative": bool(row.get("IsRelative")),
        }
    return pairs


def _sentinel_info(info):
    return _is_sentinel(info.get("warn")) or _is_sentinel(info.get("fail"))


class Command(BaseCommand):
    help = (
        "Re-evaluate stored TestInstances of one-sided myQA conditions "
        "(BoundingType = 1) against their own source execution, correcting "
        "verdict / tolerance / reference snapshots and review state. "
        "Dry-run by default; --apply writes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--task-name",
            default=None,
            help="Restrict to one myQA TaskName (default: all affected)",
        )
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="Only re-evaluate sessions completed in the last N days "
            "(default: all history)",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the corrections (default: dry-run, changes listed only)",
        )

    def handle(self, *args, **options):
        self.apply_mode = options["apply"]
        self.wanted_task = options["task_name"]
        self.days = options["days"]
        self.user = get_internal_user()
        self.lines: list[str] = []
        self.stats = {
            "pairs": 0,
            "tasknames": 0,
            "sessions": 0,
            "instances": 0,
            "verdict_changes": 0,
            "snapshot_updates": 0,
            "already_correct": 0,
            "skipped": 0,
        }

        conn = get_connection()
        try:
            pairs = discover_onesided_pairs(conn)
            if self.wanted_task:
                pairs = {k: v for k, v in pairs.items() if k == self.wanted_task}
            self.stats["pairs"] = sum(len(v) for v in pairs.values())
            self.stats["tasknames"] = len(pairs)
            self._emit(
                f"fix_myqa_onesided {'APPLY' if self.apply_mode else 'DRY-RUN'}: "
                f"{self.stats['tasknames']} TaskName(s), {self.stats['pairs']} "
                f"one-sided condition pair(s)"
            )
            for taskname in sorted(pairs):
                self._process_taskname(conn, taskname, pairs[taskname])
        finally:
            conn.close()

        self._emit(
            f"summary: sessions={self.stats['sessions']} "
            f"instances={self.stats['instances']} "
            f"verdict_changes={self.stats['verdict_changes']} "
            f"snapshot_updates={self.stats['snapshot_updates']} "
            f"already_correct={self.stats['already_correct']} "
            f"skipped={self.stats['skipped']}"
        )
        if not self.apply_mode:
            self._emit("DRY-RUN: no database rows were modified. Re-run with --apply.")
        self._write_log()

    # ------------------------------------------------------------------ utils

    def _emit(self, line):
        self.lines.append(line)
        self.stdout.write(line)

    def _write_log(self):
        stamp = timezone.now().strftime("%Y%m%d_%H%M")
        path = os.path.join(default_out_dir(), f"fix_myqa_onesided_{stamp}.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(self.lines) + "\n")
        self.stdout.write(f"log written: {path}")

    def _process_taskname(self, conn, taskname, pair_conditions):
        list_slug = slugify_name(taskname)
        taskid_slug = f"{list_slug}_taskid"
        self._emit(f"\nTaskName: {taskname} (list {list_slug})")
        for name, info in sorted(pair_conditions.items()):
            side = "lower" if info["limit_tendency"] == TENDENCY_LOWER else "upper"
            rel = " relative" if info["relative"] else ""
            self._emit(
                f"  condition: {name} ({side} bound{rel}, warn={info['warn']}, "
                f"fail={info['fail']})"
            )

        taskid_instances = (
            qa_models.TestInstance.objects.filter(
                unit_test_info__test__slug=taskid_slug,
                string_value__isnull=False,
            )
            .exclude(string_value="")
            .select_related(
                "test_list_instance", "unit_test_info__unit", "unit_test_info__test"
            )
            .order_by("test_list_instance__work_completed")
        )
        if self.days:
            cutoff = timezone.now() - datetime.timedelta(days=self.days)
            taskid_instances = taskid_instances.filter(
                test_list_instance__work_completed__gte=cutoff
            )

        # TaskName-level multi flag (gotcha #1): per-session computation
        # returns unprefixed condition names for single-step sessions, which
        # then miss the prefixed Test slugs setup created — silent skips.
        multi_flags = compute_multi_flags(conn, taskname)
        for taskid_ti in taskid_instances.iterator():
            tli = taskid_ti.test_list_instance
            exec_id = taskid_ti.string_value
            self.stats["sessions"] += 1
            try:
                numeric = extract_all_types(conn, exec_id, multi_flags=multi_flags)
            except (
                Exception
            ) as exc:  # noqa: BLE001 — one bad session must not stop the run
                self.stats["skipped"] += 1
                self._emit(f"    session {exec_id[:8]}…: extract failed ({exc})")
                continue
            if not numeric:
                continue

            # one-sided conditions present in THIS execution, keyed by the
            # slug the setup used (energy-prefixed where multi-step)
            one_sided = {}
            for display_name, info in numeric.items():
                if not isinstance(info, dict):
                    continue
                if info.get("bounding_type") != BOUNDING_ONE_SIDED:
                    continue
                if _sentinel_info(info):
                    continue
                one_sided[slugify_name(display_name)] = (display_name, info)
            if not one_sided:
                continue

            self._fix_tli(tli, one_sided, taskname)

    def _fix_tli(self, tli, one_sided, taskname):
        """Re-evaluate the TLI's instances for the one-sided conditions found
        in its own source execution. Returns the number of changed rows."""
        instances = tli.testinstance_set.select_related(
            "unit_test_info__test", "unit_test_info__unit", "reference", "tolerance"
        )
        by_slug = {
            ti.unit_test_info.test.slug: ti
            for ti in instances
            if ti.unit_test_info.test is not None
        }
        changes = []
        with transaction.atomic():
            for cond_slug, (display_name, info) in sorted(one_sided.items()):
                ti = by_slug.get(cond_slug)
                if ti is None:
                    continue  # test not linked yet (setup lag); nothing to fix
                self.stats["instances"] += 1
                change = self._reevaluate_instance(ti, info, taskname)
                if change:
                    changes.append(change)
            if changes and self.apply_mode:
                # review state follows the corrected verdicts
                tli.auto_approve(review_user=self.user)
        for line in changes:
            self._emit(line)

    def _reevaluate_instance(self, ti, info, taskname):
        """Compute the corrected state for one instance. Returns a change-list
        line (or None when already correct); writes only in apply mode."""
        relative = bool(info.get("relative"))
        bounding_type = info.get("bounding_type") or 2
        limit_tendency = info.get("limit_tendency") or 0
        expected = info.get("expected")
        warn = info.get("warn")
        fail = info.get("fail")
        value = ti.value

        new_pass_fail = _compute_pass_fail(
            value,
            expected,
            warn,
            fail,
            relative,
            bounding_type=bounding_type,
            limit_tendency=limit_tendency,
        )

        new_tol = None
        new_ref = None
        if bounding_type == BOUNDING_ONE_SIDED and not relative:
            new_tol = _get_or_create_tolerance(
                warn,
                fail,
                relative,
                self.user,
                bounding_type=bounding_type,
                limit_tendency=limit_tendency,
                expected=expected,
            )
            ref_value = expected if expected is not None else warn
            new_ref = _get_or_create_reference(
                ref_value, ti.unit_test_info.test.name, self.user
            )

        verdict_same = ti.pass_fail == new_pass_fail
        tol_same = (ti.tolerance_id or None) == (new_tol.pk if new_tol else None)
        ref_same = (ti.reference_id or None) == (new_ref.pk if new_ref else None)

        if verdict_same and tol_same and ref_same:
            self.stats["already_correct"] += 1
            return None
        # value-less instances are still processed: the band/reference are
        # test configuration, not reading data, and an old symmetric verdict
        # on an empty instance is exactly the mis-evaluation being corrected.

        parts = []
        if not verdict_same:
            parts.append(f"verdict {ti.pass_fail} -> {new_pass_fail}")
            self.stats["verdict_changes"] += 1
        if not tol_same:
            parts.append(
                f"tolerance {ti.tolerance_id} -> {new_tol.pk if new_tol else None}"
            )
            self.stats["snapshot_updates"] += 1
        if not ref_same:
            parts.append(
                f"reference {ti.reference_id} -> {new_ref.pk if new_ref else None}"
            )
            self.stats["snapshot_updates"] += 1

        line = (
            f"    [{ti.unit_test_info.unit.name}] "
            f"{ti.unit_test_info.test.name} @ "
            f"{ti.work_completed:%Y-%m-%d}: " + "; ".join(parts)
        )
        if relative and bounding_type == BOUNDING_ONE_SIDED:
            line += " (relative one-sided: no band created, old band left in place)"

        if self.apply_mode:
            ti.pass_fail = new_pass_fail
            updates = ["pass_fail"]
            if not tol_same:
                ti.tolerance = new_tol
                updates.append("tolerance")
            if not ref_same:
                ti.reference = new_ref
                updates.append("reference")
            # calculate_pass_fail=False: the verdict above is the myQA truth
            # for this execution; QATrack's own float_pass_fail would agree
            # for absolute one-sided bands (verified by test) but would
            # resurrect a stale symmetric verdict for relative one-sided
            # conditions whose old band is deliberately left in place.
            ti.save(update_fields=updates, calculate_pass_fail=False)
        return line
