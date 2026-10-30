"""Flag active UnitTestInfos a unit has never performed but peers have.

Assessment tool for the "DXR-only checks appearing on linacs" class of
mis-assignment (e.g. kV Filter constancy checks that only the DXR acquires,
listed on every linac's Daily Constancy suite as permanent blanks).

A UTI is flagged when:

* it is active,
* the unit has ZERO TestInstances for that test, and
* the same test HAS at least one TestInstance on another unit ("peer data").

Tests with no data anywhere (brand-new test families, e.g. freshly created
MPC suites awaiting backfill) are excluded by construction.

This is an ASSESSMENT report, not an auto-fix: peer-data patterns can be
legitimate (e.g. different reference chambers used for different energies).
Physicists review the CSV and act deliberately — either extending the
``condition_unit_allowlists`` in myqa_centre_config.yaml (durable prevention),
or passing ``--deactivate`` for a reviewed batch (deactivation is durable: the
UnitTestCollection save signal only sets ``active`` on freshly created UTIs).

Dry-run by default; writes a CSV report and prints a per-list summary.
"""

import csv
import datetime
import os
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db.models import Count, Max

from qatrack.qa import models


class Command(BaseCommand):
    help = (
        "Report active UnitTestInfos with no local data whose test has data on "
        "other units (mis-assignment assessment). Writes a CSV; pass "
        "--deactivate to deactivate the flagged UTIs after review."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--units",
            default="",
            help="Comma-separated unit names/numbers to assess (default: all units).",
        )
        parser.add_argument(
            "--min-peers",
            type=int,
            default=1,
            help="Minimum number of other units with data for the test (default 1).",
        )
        parser.add_argument(
            "--out",
            default="",
            help="CSV output path (default: <repo>/pdf/unperformed_utis_<date>.csv).",
        )
        parser.add_argument(
            "--deactivate",
            action="store_true",
            help="Deactivate the flagged UTIs (durable — the membership-save "
            "signal only sets active on creation). Use after physics review.",
        )

    def handle(self, *args, **options):
        units = models.Unit.objects.all()
        if options["units"]:
            wanted = {w.strip() for w in options["units"].split(",") if w.strip()}
            matched = [u for u in units if u.name in wanted or str(u.number) in wanted]
            if not matched:
                self.stderr.write("No matching units.")
                return
            units = models.Unit.objects.filter(pk__in=[u.pk for u in matched])

        # active UTIs of the target units whose (unit, test) pair has zero
        # instances, while the test HAS instances on other units. TestInstance
        # has no direct test FK, so aggregate per (test, unit) via the UTI.
        ti_rows = models.TestInstance.objects.values(
            "unit_test_info__test_id", "unit_test_info__unit_id"
        ).annotate(n=Count("id"))
        per_test_units: dict[int, set[int]] = defaultdict(set)
        for row in ti_rows:
            per_test_units[row["unit_test_info__test_id"]].add(
                row["unit_test_info__unit_id"]
            )

        newest_by_test = {
            row["unit_test_info__test_id"]: row["max_wc"]
            for row in models.TestInstance.objects.values(
                "unit_test_info__test_id"
            ).annotate(max_wc=Max("work_completed"))
        }

        candidates = models.UnitTestInfo.objects.filter(
            active=True, unit__in=units
        ).select_related(
            "unit",
            "test",
        )

        flagged = []
        for uti in candidates:
            with_data = per_test_units.get(uti.test_id, set())
            if uti.unit_id in with_data:
                continue  # unit has performed this test
            peers = len(with_data - {uti.unit_id})
            if peers < options["min_peers"]:
                continue
            flagged.append((uti, peers))

        flagged.sort(key=lambda t: (t[0].unit.name, t[0].test.name))

        rows = []
        for uti, peers in flagged:
            lists_ = list(
                models.TestListMembership.objects.filter(test=uti.test).values_list(
                    "test_list__name",
                    flat=True,
                )[:4]
            )
            newest = newest_by_test.get(uti.test_id)
            rows.append(
                {
                    "unit": uti.unit.name,
                    "unit_number": uti.unit.number,
                    "test": uti.test.name,
                    "slug": uti.test.slug,
                    "uti_id": uti.pk,
                    "peer_units": peers,
                    "lists": "; ".join(lists_),
                    "newest_peer_data": newest.strftime("%Y-%m-%d") if newest else "",
                }
            )

        # per-(unit, first-list) summary
        summary = defaultdict(int)
        for r in rows:
            summary[
                (
                    r["unit"],
                    r["lists"].split(";")[0].strip() if r["lists"] else "(no list)",
                )
            ] += 1

        self.stdout.write("")
        self.stdout.write(f"Flagged UTIs: {len(rows)}")
        by_unit = defaultdict(int)
        for r in rows:
            by_unit[r["unit"]] += 1
        for unit_name, n in sorted(by_unit.items(), key=lambda kv: -kv[1]):
            self.stdout.write(f"  {unit_name}: {n}")
        if rows:
            self.stdout.write("")
            self.stdout.write("Top lists:")
            for (unit_name, list_name), n in sorted(
                summary.items(), key=lambda kv: -kv[1]
            )[:15]:
                self.stdout.write(f"  {unit_name} | {list_name}: {n}")

        if rows:
            out = options["out"] or os.path.join(
                self._default_out_dir(),
                f"unperformed_utis_{datetime.date.today():%Y-%m-%d}.csv",
            )
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "w", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
            self.stdout.write(f"CSV written to {out}")

        if options["deactivate"]:
            if not rows:
                self.stdout.write("Nothing to deactivate.")
                return
            ids = [r["uti_id"] for r in rows]
            n = models.UnitTestInfo.objects.filter(pk__in=ids).update(active=False)
            self.stdout.write(self.style.WARNING(f"Deactivated {n} UTIs."))
        else:
            self.stdout.write(
                self.style.NOTICE(
                    "Assessment only — no changes made. Review the CSV, then "
                    "re-run with --deactivate for a reviewed batch, or extend "
                    "condition_unit_allowlists in myqa_centre_config.yaml for "
                    "durable prevention."
                )
            )

    @staticmethod
    def _default_out_dir():
        # same folder the report suite uses (0o777, mirrored workflow)
        from django.conf import settings

        out_dir = getattr(settings, "QA_REPORTS_OUT_DIR", None)
        if out_dir:
            return out_dir
        repo_root = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
        )
        return os.path.join(repo_root, "pdf")
