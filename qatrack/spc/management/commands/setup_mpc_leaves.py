"""Create the MPC individual-leaf test list (Collimation Devices leaves).

Individual MLC leaf rows are hard-excluded by QCPump's ``EXCLUDED_TESTS``; the
leaf-only pump subclass in ``~/qcpump-runner`` (change spc-engine, task 2.5)
re-admits them and uploads to the list created here. Slugs mirror the pump
convention exactly (``mpc_slugify("{csv_name}_{beam_label}")``) — slug parity is
load-bearing for the API upload.

The list name deliberately does NOT start with ``MPC: `` so the daily QA bundle
resolver never picks it up, and the UTCs use a non-canonical frequency with
``auto_schedule=False`` so the archive/compliance/due-date selection rules skip
them (spec: new lists must not alter existing reports).
"""

import csv
from pathlib import Path

import yaml
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from qatrack.myqa_import import _get_or_create_tolerance
from qatrack.qa.management.commands.setup_mpc_tests import (
    ContentType_id_testlist,
    _default_category,
    _mpc_baseline_reference,
    _pretty_metric,
    mpc_slugify,
    parse_mpc_dirname,
)
from qatrack.qa.models import (
    AutoReviewRuleSet,
    Frequency,
    Test,
    TestList,
    TestListMembership,
    Unit,
    UnitTestCollection,
    UnitTestInfo,
)
from qatrack.qa.utils import get_internal_user
from qatrack.reports.qa_selection import previous_month_window, select_archive_utcs

DEVICE_MAP = (
    Path(__file__).parents[3] / "qa" / "management" / "commands" / "mpc_device_map.yaml"
)

# The row prefixes QCPump excludes (qcpump mpc.py EXCLUDED_TESTS) — these are
# exactly the individual-leaf/backlash rows this command admits.
LEAF_PREFIXES = (
    "CollimationGroup/MLCGroup/MLCLeavesA/MLCLeaf",
    "CollimationGroup/MLCGroup/MLCLeavesB/MLCLeaf",
    "CollimationGroup/MLCBacklashGroup/MLCBacklashLeavesA/MLCBacklashLeaf",
    "CollimationGroup/MLCBacklashGroup/MLCBacklashLeavesB/MLCBacklashLeaf",
    "CollimationDevicesGroup/MLCGroup/MLCPosition0/MLCLeavesA/MLCLeaf",
    "CollimationDevicesGroup/MLCGroup/MLCPosition0/MLCLeavesB/MLCLeaf",
    "CollimationDevicesGroup/MLCGroup/MLCPosition1/MLCLeavesA/MLCLeaf",
    "CollimationDevicesGroup/MLCGroup/MLCPosition1/MLCLeavesB/MLCLeaf",
    "CollimationDevicesGroup/MLCGroup/MLCPosition2/MLCLeavesA/MLCLeaf",
    "CollimationDevicesGroup/MLCGroup/MLCPosition2/MLCLeavesB/MLCLeaf",
    "CollimationDevicesGroup/MLCBacklashGroup/MLCBacklashLeavesA/MLCBacklashLeaf",
    "CollimationDevicesGroup/MLCBacklashGroup/MLCBacklashLeavesB/MLCBacklashLeaf",
)

LIST_NAME = "MPC Leaf Checks: Collimation Devices"


def is_leaf_row(name):
    return any(p in name for p in LEAF_PREFIXES)


def latest_collimation_csv(share_dir):
    """Newest Collimation Devices session Results.csv under a machine's MPCChecks."""
    best = None
    if not share_dir.exists():
        return None
    for session in share_dir.iterdir():
        if session.is_dir() and "CollimationDevices" in session.name:
            candidate = session / "Results.csv"
            if candidate.exists() and (best is None or session.name > best.parent.name):
                best = candidate
    return best


class Command(BaseCommand):
    help = "Create the MPC individual-leaf test list/UTCs (change spc-engine, task 2.4)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Write (default: dry-run)"
        )
        parser.add_argument(
            "--machines", default="", help="Comma-separated share keys to restrict to"
        )
        parser.add_argument(
            "--device-map", default=str(DEVICE_MAP), help="mpc_device_map.yaml path"
        )

    def handle(self, *args, **options):
        apply_mode = options["apply"]
        wanted = {m.strip() for m in options["machines"].split(",") if m.strip()}
        with open(options["device_map"]) as f:
            cfg = yaml.safe_load(f)
        root = cfg.get("root", "/mnt/va_transfer_ro")
        machines = {
            share: m
            for share, m in cfg.get("machines", cfg).items()
            if isinstance(m, dict)
            and m.get("serial")
            and m.get("mode", "recurring") in ("recurring", "research")
            and (not wanted or share in wanted)
        }
        if not machines:
            raise CommandError("No recurring machines matched (--machines?)")

        internal_user = get_internal_user()
        discover = {}  # share -> (latest csv path, {row name: threshold})
        for share, mcfg in sorted(machines.items()):
            # Directory serials are the full Varian serial ("H192361"); the map
            # stores the filename SN suffix ("2361").
            serial_dir = f"H19{mcfg['serial']}"
            share_dir = (
                Path(mcfg.get("root_override", root))
                / share
                / "TDS"
                / serial_dir
                / "MPCChecks"
            )
            csv_path = latest_collimation_csv(share_dir)
            if csv_path is None:
                self.stdout.write(
                    self.style.WARNING(
                        f"  {share}: no Collimation Devices session found"
                    )
                )
                continue
            rows = {}
            with open(csv_path, encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.reader(fh)
                next(reader, None)
                for row in reader:
                    if len(row) < 2:
                        continue
                    name = row[0].strip()
                    if is_leaf_row(name):
                        rows[name] = row[2].strip() if len(row) > 2 else ""
            discover[share] = (
                csv_path,
                rows,
                (parse_mpc_dirname(csv_path.parent.name) or {}).get("beam_label"),
            )
            self.stdout.write(
                f"  {share}: {len(rows)} leaf rows in {csv_path.parent.name}"
            )

        if not discover:
            raise CommandError("No leaf rows discovered on any share")
        beam_labels = {label for _p, _r, label in discover.values() if label}
        if len(beam_labels) != 1:
            raise CommandError(
                f"Expected one beam label across machines, got {sorted(beam_labels)} — "
                "review sessions or restrict --machines."
            )
        beam_label = beam_labels.pop()
        unique_rows = {}
        for _path, rows, _label in discover.values():
            unique_rows.update(rows)
        self.stdout.write(
            f"Unique leaf rows across machines: {len(unique_rows)} (expect 480)"
        )
        if len(unique_rows) != 480:
            self.stderr.write(
                self.style.WARNING("Unexpected leaf-row count — review before --apply.")
            )

        if not apply_mode:
            self.stdout.write("Dry-run complete. Re-run with --apply to create.")
            return

        freq = (
            Frequency.objects.filter(slug__iexact="other").first()
            or Frequency.objects.filter(name__iexact="Other").first()
        )
        if freq is None:
            raise CommandError(
                "Frequency 'Other' (slug 'other') not found — create it in admin first "
                "(non-canonical, so archive selection skips leaf UTCs)."
            )
        ruleset = AutoReviewRuleSet.objects.filter(is_default=True).first()
        category = _default_category()
        ref = _mpc_baseline_reference(internal_user)

        with transaction.atomic():
            tl, tl_created = TestList.objects.get_or_create(
                slug=mpc_slugify(LIST_NAME),
                defaults={
                    "name": LIST_NAME,
                    "description": (
                        "Varian MPC individual MLC leaf results (Collimation Devices "
                        "checks) via the leaf-only QCPump subclass. Excluded from the "
                        "daily bundle, archive and compliance selection by design."
                    ),
                    "created_by": internal_user,
                    "modified_by": internal_user,
                },
            )
            tests = []
            for order, name in enumerate(sorted(unique_rows), start=1):
                slug = mpc_slugify(f"{name}_{beam_label}")
                test, _created = Test.objects.get_or_create(
                    slug=slug,
                    defaults={
                        "name": f"MPC {beam_label} {_pretty_metric(name)}",
                        "type": "simple",
                        "autoreviewruleset": ruleset,
                        "category": category,
                        "description": f"Varian MPC individual leaf row: {name}",
                        "created_by": internal_user,
                        "modified_by": internal_user,
                    },
                )
                TestListMembership.objects.get_or_create(
                    test_list=tl, test=test, defaults={"order": order}
                )
                tests.append((test, unique_rows[name]))
            self.stdout.write(
                f"List '{LIST_NAME}': {'created' if tl_created else 'exists'}, {len(tests)} tests"
            )

            for share, mcfg in sorted(machines.items()):
                # Device map units are keyed by unit_name (serials in the map
                # are filename suffixes, not the DB serial_number).
                unit = (
                    Unit.objects.filter(name=mcfg["unit_name"]).first()
                    or Unit.objects.filter(
                        serial_number__endswith=mcfg["serial"]
                    ).first()
                )
                if unit is None:
                    self.stderr.write(
                        self.style.WARNING(
                            f"  {share}: no unit for {mcfg['unit_name']} — skipped"
                        )
                    )
                    continue
                utc, utc_created = UnitTestCollection.objects.get_or_create(
                    unit=unit,
                    frequency=freq,
                    content_type_id=ContentType_id_testlist(),
                    object_id=tl.pk,
                    defaults={"active": True, "auto_schedule": False, "name": tl.name},
                )
                if utc_created:
                    self.stdout.write(
                        f"  {share}: UTC created for {unit.name} (freq Other, no auto-schedule)"
                    )
                for test, threshold_str in tests:
                    try:
                        threshold = float(threshold_str)
                    except (TypeError, ValueError):
                        threshold = None
                    tol = (
                        _get_or_create_tolerance(
                            round(threshold * 0.75, 6),
                            threshold,
                            relative=False,
                            internal_user=internal_user,
                        )
                        if threshold
                        else None
                    )
                    uti, _ = UnitTestInfo.objects.get_or_create(
                        unit=unit,
                        test=test,
                        defaults={"tolerance": tol, "reference": ref, "active": True},
                    )
                    # Mirrors setup_mpc_tests: keep tolerance AND the shared
                    # zero reference attached (without the reference every
                    # row evaluates no_tol and thresholds never apply).
                    if uti.tolerance_id != (
                        tol.pk if tol else None
                    ) or uti.reference_id != (ref.pk if ref else None):
                        uti.tolerance = tol
                        uti.reference = ref
                        uti.save(update_fields=["tolerance", "reference"])

        # No-leak spot check (spec: new lists must not alter existing reports)
        start, end = previous_month_window()
        leaked = [
            u.name for u in select_archive_utcs(start, end) if u.name == LIST_NAME
        ]
        self.stdout.write(
            f"Archive leak check: leaf UTC {'LEAKED' if leaked else 'absent'} ✓"
        )
        self.stdout.write(
            "Registry hook: this area joins the SPC scope on the next spc_sync_series."
        )
