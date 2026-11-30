"""Create QATrack+ objects for Varian MPC results (QCPump MPC pump integration).

Phase 1 of the MPC daily-QA integration. For each machine share declared in
``mpc_device_map.yaml`` this command:

* scans the machine's TDS ``MPCChecks`` folder filenames to inventory which
  (check type, beam) combinations the machine actually performs;
* reads each beam's most recent ``Results.csv`` to collect metric names and the
  machine's own thresholds;
* creates the four MPC TestLists (``MPC: <check type>``), shared numeric Tests
  keyed by the QCPump MPC pump's exact slug convention
  (``slugify(csv_name + "_" + beam_label)``), per-unit tolerances
  (warn = 75 % of the file threshold, action = the threshold), UTIs, and one
  active Daily UTC per (unit, list) whose **name equals the list name
  verbatim** — the pump resolves its upload target via
  ``qa/unittestcollections?name=<list name>&unit__number=<n>`` and skips
  records unless exactly one UTC matches;
* updates ``units_unit.serial_number`` to the filename SNs where they differ.

Dry-run by default; pass ``--apply`` to write. Idempotent — safe to re-run
(e.g. after the LA512 xlsx converter produces a virtual share).

Slug/beam-label parity with the pump is critical: :func:`mpc_slugify` and the
filename regex below are verbatim ports of qcpump v0.3.17
``qcpump/pumps/common/qatrack.py`` and ``qcpump/contrib/pumps/mpc/mpc.py``
(see tests/test_setup_mpc_tests.py).
"""

import csv
import os
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

import yaml
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from qatrack.myqa_import import _get_or_create_tolerance
from qatrack.qa.models import (
    NUMERICAL,
    AutoReviewRuleSet,
    Category,
    Frequency,
    Reference,
    Test,
    TestList,
    TestListMembership,
    UnitTestCollection,
    UnitTestInfo,
)
from qatrack.qa.utils import get_internal_user
from qatrack.units.models import Unit

# ---------------------------------------------------------------------------
# Verbatim ports from qcpump v0.3.17 (slug + filename parity is load-bearing)
# ---------------------------------------------------------------------------

TEST_TO_SLUG_REPLACEMENTS = [
    ("Â", ""),
    ("/", "_"),
    (" ", "_"),
    (".", "_"),
    ("-", "_"),
    ("[mm]", "mm"),
    ("[°]", "deg"),
    ("[%]", "per"),
]


def _django_slugify(value):
    """ASCII slug with underscores preserved (as qcpump derives from Django's)."""
    value = str(value)
    value = (
        unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    )
    value = re.sub(r"[^\w\s-]", "", value.lower())
    return re.sub(r"[-\s]+", "-", value).strip("-_")


def mpc_slugify(value):
    """Exact port of qcpump.pumps.common.qatrack.slugify."""
    for repl, with_ in TEST_TO_SLUG_REPLACEMENTS:
        value = value.replace(repl, with_)
    value = _django_slugify(value)
    while "__" in value:
        value = value.replace("__", "_")
    if value and value[0] in "0123456789":
        value = "_" + value
    return value.lower()


MPC_PATH_RE = re.compile(
    r"""
     .*                     # preamble like NDS-WKS
     -SN(?P<serial_no>\w+)  # serial number
     -(?P<date>\d\d\d\d\-\d\d\-\d\d\-\d\d\-\d\d\-\d\d)    # YYYY-MM-DD-HH-MM-SS
     -(?P<beam_num>\d\d\d\d)
     -(?P<template>[a-zA-Z]+)       # template e.g. BeamCheckTemplate
     (?P<energy>[\d\.]+)        # energy like 6, 9, 12, 2.5
     (?P<beam_type>[xXeE]+)  # beam type like x, e
     (?P<fff>[fF]+)?        # is FFF or not?
     (?P<hdtse>[HDTSE]+)?      # Whether an HDTSE beam
     (?P<mvkv>[MVkV]+)?
     (?P<enhanced>[EnhancedCouch])?      # Whether enhanced test or not e.g. MVkVEnhancedCouch
 """,
    re.X,
)

MPC_PATH_RE_OLD = re.compile(
    r"""
     .*
     -SN(?P<serial_no>\w+)
     -(?P<date>\d\d\d\d\-\d\d\-\d\d\-\d\d\-\d\d\-\d\d)    # YYYY-MM-DD-HH-MM-SS
     -(?P<beam_num>\d\d\d\d)
     -(?P<energy>[\d\.]+)        # energy like 6, 9, 12, 2.5
     (?P<beam_type>[xXeE]+)  # beam type like x, e
     (?P<fff>[fF]+)?        # is FFF or not?
     (?P<hdtse>[HDTSE]+)?      # Whether an HDTSE beam
     (?P<mvkv>[MVkV]+)?
     -(?P<template>[a-zA-Z]+)       # template e.g. Beam or Geometry
     (?P<enhanced>[EnhancedCouch])?
 """,
    re.X,
)

ENH_COUCH_CHECKS = "Enhanced Couch Checks"
ENH_MLC_CHECKS = "Enhanced MLC Checks"
COLL_DEVICES_CHECKS = "Collimation Devices Checks"
BEAM_CHECKS = "Beam Checks"
GEOMETRY_CHECKS = "Geometry Checks"
BEAM_AND_GEOMETRY_CHECKS = "Beam and Geometry Checks"  # pump fallback bucket

LIST_NAME_PREFIX = "MPC: "

# Per-leaf MLC results are excluded by the pump (verbatim from
# qcpump/contrib/pumps/mpc/mpc.py) — don't create Tests for them.
EXCLUDED_TESTS = [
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
]

# Repo root = 5 dirnames up from this file
_REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
)
DEVICE_MAP = os.path.join(
    _REPO_ROOT, "qatrack", "qa", "management", "commands", "mpc_device_map.yaml"
)


def parse_mpc_dirname(name):
    """Parse an MPC run dirname/filename; return meta dict or None if unparsable.

    Tries the modern template-first convention, then the pre-2018
    ``-{energy}{beam}-{template}`` convention (verbatim fallback order from
    the pump's ``mpc_path_to_meta``).
    """
    try:
        meta = MPC_PATH_RE.match(name).groupdict()
    except AttributeError:
        try:
            meta = MPC_PATH_RE_OLD.match(name).groupdict()
        except AttributeError:
            return None
    meta["fff"] = "FFF" if meta["fff"] else ""
    if meta["fff"]:
        meta["beam_type"] = "FFF"
    elif meta["hdtse"]:
        meta["beam_type"] = "HDTSE"
    else:
        meta["beam_type"] = meta["beam_type"].upper()
    meta["mvkv"] = meta["mvkv"] or ""
    meta["enhanced"] = meta["enhanced"] or ""
    # Beam label used by the pump in test slugs: energy + FFF/HDTSE/upper(x|e)
    meta["beam_label"] = f"{meta['energy']}{meta['beam_type']}"
    return meta


def template_group(path):
    """Classification mirrored from the BCHC-patched qcpump MPC pump
    (template-family buckets — each QATrack+ list stays homogeneous; see
    qcpump/contrib/pumps/mpc/mpc.py)."""
    p = str(path)
    if "BeamCheckTemplate" in p:
        return BEAM_CHECKS
    elif "Enhanced" in p and "Couch" in p:
        return ENH_COUCH_CHECKS
    elif "Enhanced" in p and "MLC" in p:
        return ENH_MLC_CHECKS
    elif "Collimation" in p and "Devices" in p:
        return COLL_DEVICES_CHECKS
    elif "GeometryCheckTemplate" in p:
        return GEOMETRY_CHECKS
    return BEAM_AND_GEOMETRY_CHECKS


def include_test(name):
    return not any(ex in name for ex in EXCLUDED_TESTS)


def _read_results_csv(path):
    """Yield (metric_name, threshold_str) for includable rows of a Results.csv."""
    with open(path, encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        try:
            next(reader)  # header
        except StopIteration:
            return
        for row in reader:
            if len(row) < 2:
                continue
            name = row[0].strip()
            if not name or not include_test(name):
                continue
            threshold = row[2].strip() if len(row) > 2 else ""
            yield name, threshold


def _pretty_metric(csv_name):
    """Human display name for a CSV metric path, e.g.

    ``BeamGroup/BeamOutputChange [%]`` -> ``Beam Output Change (%)``.

    All segments after the leading group are included so structurally
    distinct metrics stay distinct: ``…/JawsPosition0/JawX1 [mm]`` ->
    ``Jaws Group Jaws Position 0 Jaw X1 (mm)`` (``JawX1`` alone would collide
    across JawsPosition0..N on Test.name's UNIQUE constraint).
    """
    segments = csv_name.split("/")
    parts = segments[1:] if len(segments) > 1 else segments
    tail = parts[-1]
    m = re.search(r"\[([^\]]+)\]", tail)
    unit = f" ({m.group(1)})" if m else ""
    words = []
    for part in parts:
        base = re.sub(r"\[[^\]]+\]", "", part).strip()
        base = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", base)
        base = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", base)
        base = re.sub(r"(?<=[a-z])(?=\d)", " ", base)
        words.append(re.sub(r"\s+", " ", base).strip())
    return f"{' '.join(words)}{unit}"


def _default_category() -> Category:
    """Resolve a default Category for new Tests (same fallback ladder as
    setup_myqa_tests)."""
    try:
        return Category.objects.get(slug="uncategorised")
    except Category.DoesNotExist:
        pass
    first = Category.objects.order_by("id").first()
    if first is not None:
        return first
    return Category.objects.get(pk=1)


def _default_autoreview_ruleset():
    """The Default AutoReviewRuleSet (ok/tolerance/no_tol/not_done → Approved).

    API-uploaded TLIs auto-review per-Test via ``TestInstance.auto_review()``,
    which reads ``Test.autoreviewruleset`` — unlike the ORM import path, there
    is no explicit ``tli.auto_approve()`` call, so every MPC Test must carry
    the Default set for passing TLIs to auto-approve.
    """
    return AutoReviewRuleSet.objects.filter(is_default=True).first()


def _mpc_baseline_reference(internal_user):
    """The shared zero Reference for MPC metrics.

    MPC reports values as *changes relative to the machine's own baseline*
    (output change %, center shifts mm, ...), so ``reference = 0`` is the
    correct comparison for every metric. Without a reference,
    ``TestInstance.calculate_pass_fail()`` returns ``no_tol`` and the machine
    thresholds attached to each UTI are never evaluated.
    """
    ref, created = Reference.objects.get_or_create(
        name="MPC baseline (0)",
        type=NUMERICAL,
        defaults={
            "value": 0.0,
            "created_by": internal_user,
            "modified_by": internal_user,
        },
    )
    return ref


class Command(BaseCommand):
    help = (
        "Create TestLists/Tests/UTIs/UTCs (and serial-number fixes) for Varian "
        "MPC results consumed by the QCPump MPC pump. Dry-run by default; "
        "pass --apply to write."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write objects to the database (default: dry-run).",
        )
        parser.add_argument(
            "--machines",
            default="",
            help="Comma-separated subset of machine share keys from "
            "mpc_device_map.yaml (default: all).",
        )
        parser.add_argument(
            "--skip-serials",
            action="store_true",
            help="Don't update units_unit.serial_number.",
        )
        parser.add_argument(
            "--device-map",
            default=DEVICE_MAP,
            help="Path to mpc_device_map.yaml.",
        )

    # ------------------------------------------------------------------
    # Share scanning
    # ------------------------------------------------------------------

    def _scan_machine(self, share, root):
        """Inventory (check_type, beam_label) -> latest readable Results.csv.

        Returns (inventory, n_unparsable) where inventory maps
        ``check_type -> {beam_label: (template, csv_path, {metric: threshold})}``.

        The key includes the template family: ``BeamCheckTemplate10x`` (3 beam
        metrics) and ``GeometryCheckTemplate6xMVkV`` (70+ collimation metrics)
        both classify as "Beam and Geometry Checks", and picking one latest
        file across families would inflate the inventory (dirname sort puts
        ``Geometry`` after ``Beam``). The newest few candidates per key are
        tried, since aborted runs leave folders without a Results.csv.
        """
        mpcc = Path(root) / share / "TDS"
        inventory: dict[str, dict[str, tuple]] = defaultdict(dict)
        n_unparsable = 0
        if not mpcc.is_dir():
            raise CommandError(f"Share root not mounted or missing: {mpcc}")

        # serial dirs live at <share>/TDS/<H-serial>/MPCChecks
        candidates = defaultdict(list)  # (check_type, template, beam) -> [(name, csv)]
        for serial_dir in sorted(p for p in mpcc.iterdir() if p.is_dir()):
            checks = serial_dir / "MPCChecks"
            if not checks.is_dir():
                continue
            for entry in sorted(checks.iterdir()):
                if entry.is_dir():
                    csv_path = entry / "Results.csv"
                    name = entry.name
                elif entry.suffix.lower() == ".csv" and entry.name == "Results.csv":
                    csv_path = entry
                    name = entry.parent.name
                else:
                    continue
                meta = parse_mpc_dirname(name)
                if meta is None:
                    n_unparsable += 1
                    continue
                key = (template_group(name), meta["template"], meta["beam_label"])
                candidates[key].append((name, csv_path))

        for (check_type, template, beam_label), cands in sorted(candidates.items()):
            # newest first; use the first candidate whose CSV is readable and
            # non-empty (aborted runs leave folders without Results.csv).
            # Decommissioned machines can have long tails of empty husk dirs
            # (LA414: 10 consecutive Enhanced Couch husks 2025-09..2026-07), so
            # try deep enough to reach the last real data instead of dropping
            # the family/beam entirely.
            for _, csv_path in sorted(cands, reverse=True)[:50]:
                thresholds = {}
                try:
                    for metric, threshold in _read_results_csv(csv_path):
                        thresholds[metric] = threshold
                except OSError as exc:
                    self.stderr.write(
                        self.style.WARNING(f"  could not read {csv_path}: {exc}")
                    )
                    continue
                if thresholds:
                    existing = inventory[check_type].get(beam_label)
                    if existing is None:
                        inventory[check_type][beam_label] = (
                            template,
                            str(csv_path),
                            thresholds,
                        )
                    else:
                        # A unit may have used more than one template family
                        # for the same check type + beam (e.g. LA524's plain
                        # GeometryCheckTemplate6xMVkV era before switching to
                        # the Enhanced Couch template). Union the metric sets
                        # so historical values still have UTIs to land in.
                        prev_template, prev_path, prev_thresholds = existing
                        merged = dict(prev_thresholds)
                        merged.update(thresholds)
                        templates = (
                            prev_template
                            if template in prev_template
                            else f"{prev_template}+{template}"
                        )
                        inventory[check_type][beam_label] = (
                            templates,
                            str(csv_path),
                            merged,
                        )
                    break

        return inventory, n_unparsable

    # ------------------------------------------------------------------
    # Object creation helpers
    # ------------------------------------------------------------------

    def _ensure_test_list(self, name, internal_user, counts, created_lists):
        slug = mpc_slugify(name)
        tl, created = TestList.objects.get_or_create(
            slug=slug,
            defaults={
                "name": name,
                "description": "Varian MPC results uploaded by the QCPump MPC "
                "pump (user_key dedup). Part of the MPC daily-QA integration.",
                "created_by": internal_user,
                "modified_by": internal_user,
            },
        )
        if created:
            counts["test_lists"] = counts.get("test_lists", 0) + 1
            created_lists.append(name)
        elif tl.name != name:
            tl.name = name
            tl.save(update_fields=["name"])
        return tl

    def _ensure_test(self, csv_name, beam_label, check_type, internal_user, counts):
        slug = mpc_slugify(f"{csv_name}_{beam_label}")
        name = f"MPC {beam_label} {_pretty_metric(csv_name)}"
        try:
            with transaction.atomic():
                test, created = Test.objects.get_or_create(
                    slug=slug,
                    defaults={
                        "name": name,
                        "type": "simple",
                        "autoreviewruleset": _default_autoreview_ruleset(),
                        "description": (
                            f"Varian MPC metric from Results.csv: {csv_name}\n"
                            f"Check type: {check_type}. Uploaded by the QCPump "
                            f"MPC pump; slug matches the pump convention."
                        ),
                        "category": _default_category(),
                        "created_by": internal_user,
                        "modified_by": internal_user,
                    },
                )
        except Exception:
            # Test.name UNIQUE — same-name/different-slug pre-existing
            test = Test.objects.filter(name=name).first()
            if test is None:
                raise
            created = False
        if not created and test.name != name:
            # naming scheme evolved (or was corrected): rename in a savepoint
            try:
                with transaction.atomic():
                    test.name = name
                    test.save(update_fields=["name"])
            except Exception:
                pass  # name collision — keep existing name
        if not created and test.autoreviewruleset_id is None:
            # pre-allowlist-era tests: stamp the Default auto-review rule set
            # so API-uploaded TLIs can auto-review
            test.autoreviewruleset = _default_autoreview_ruleset()
            test.save(update_fields=["autoreviewruleset"])
        if created:
            counts["tests"] = counts.get("tests", 0) + 1
        return test, created

    def _ensure_tolerance(
        self, threshold_str, warn_fraction, unit_name, internal_user, counts
    ):
        try:
            threshold = float(threshold_str)
        except (TypeError, ValueError):
            return None
        warn = round(threshold * warn_fraction, 6)
        tol = _get_or_create_tolerance(
            warn, threshold, relative=False, internal_user=internal_user
        )
        if tol is not None:
            counts.setdefault("tolerances", set())
            counts["tolerances"].add(tol.pk)
        return tol

    # ------------------------------------------------------------------
    # Main
    # ------------------------------------------------------------------

    def handle(self, *args, **options):
        apply_mode = options["apply"]
        with open(options["device_map"]) as f:
            cfg = yaml.safe_load(f)

        root = cfg.get("share_root", "/mnt/va_transfer_ro")
        warn_fraction = float(cfg.get("warn_fraction", 0.75))
        freq_slug = cfg.get("frequency", "Daily")
        machines = cfg["machines"]
        if options["machines"]:
            wanted = {m.strip() for m in options["machines"].split(",") if m.strip()}
            machines = {k: v for k, v in machines.items() if k in wanted}
            if not machines:
                raise CommandError("No requested machines found in device map")

        # Resolve units up front so a typo aborts before scanning shares.
        units = {}
        for share, mcfg in machines.items():
            unit = Unit.objects.filter(name=mcfg["unit_name"]).first()
            if unit is None:
                raise CommandError(
                    f"Unit {mcfg['unit_name']!r} (share {share}) not found"
                )
            units[share] = unit

        # Scan shares (filename inventory + latest Results.csv per beam).
        scans = {}
        for share in machines:
            # Per-machine root override (e.g. LA512's converter-built archive
            # lives on local disk rather than under share_root).
            share_root = machines[share].get("root_override", root)
            self.stdout.write(f"Scanning {share} ...")
            inventory, n_unparsable = self._scan_machine(share, share_root)
            if n_unparsable:
                self.stderr.write(
                    self.style.WARNING(
                        f"  {share}: {n_unparsable} unparsable Results.csv "
                        f"locations (e.g. KVSCheckTemplate) — skipped here and "
                        f"by the patched pump."
                    )
                )
            scans[share] = inventory
            for check_type, beams in sorted(inventory.items()):
                self.stdout.write(
                    f"  {share} {check_type}: beams={sorted(beams)} "
                    f"metrics={ {b: len(t[2]) for b, t in sorted(beams.items())} }"
                )

        # Build the full plan.
        # tests[(check_type, csv_name, beam_label)] ; per-unit UTI specs
        test_specs: dict[tuple, dict] = {}
        uti_specs: dict[str, dict[tuple, str]] = (
            {}
        )  # unit_name -> (ct, metric, beam) -> threshold
        for share, inventory in scans.items():
            unit_name = machines[share]["unit_name"]
            for check_type, beams in inventory.items():
                for beam_label, (_, _, thresholds) in sorted(beams.items()):
                    for metric, threshold in sorted(thresholds.items()):
                        key = (check_type, metric, beam_label)
                        test_specs.setdefault(key, {})
                        uti_specs.setdefault(unit_name, {})[key] = threshold

        # Order memberships deterministically per list.
        plan_lists: dict[str, list[tuple]] = defaultdict(list)
        for check_type, metric, beam_label in test_specs:
            plan_lists[f"{LIST_NAME_PREFIX}{check_type}"].append((metric, beam_label))
        for name in plan_lists:
            plan_lists[name].sort()

        serial_changes = []
        if not options["skip_serials"]:
            for share, mcfg in machines.items():
                unit = units[share]
                if unit.serial_number != mcfg["serial"]:
                    serial_changes.append(
                        (unit.name, unit.serial_number, mcfg["serial"])
                    )

        # ----------------------- report -----------------------
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("Plan"))
        for list_name in sorted(plan_lists):
            self.stdout.write(f"  {list_name}: {len(plan_lists[list_name])} tests")
        n_utis = sum(len(v) for v in uti_specs.values())
        self.stdout.write(f"  UTIs: {n_utis} across {len(uti_specs)} units")
        self.stdout.write(
            f"  UTCs: {sum(1 for share, inv in scans.items() for ct in inv)} "
            f"(one per unit per check type present)"
        )
        if serial_changes:
            for uname, old, new in serial_changes:
                self.stdout.write(f"  serial: {uname}: {old!r} -> {new!r}")
        sample = sorted(test_specs)[:5]
        for ct, metric, beam in sample:
            self.stdout.write(f"  test: {mpc_slugify(f'{metric}_{beam}')}  [{ct}]")
        self.stdout.write("")

        if not apply_mode:
            self.stdout.write(
                self.style.SUCCESS("Dry-run complete. Re-run with --apply to write.")
            )
            return

        internal_user = get_internal_user()
        freq = Frequency.objects.filter(slug__iexact=freq_slug).first()
        if freq is None:
            freq = Frequency.objects.filter(name__iexact=freq_slug).first()
        if freq is None:
            raise CommandError(f"Frequency {freq_slug!r} not found")
        groups = Group.objects.all()
        counts: dict = {}
        created_lists: list[str] = []
        ref = _mpc_baseline_reference(internal_user)

        with transaction.atomic():
            # Serial numbers first — uploads route by serial from now on.
            if not options["skip_serials"]:
                for uname, _, new in serial_changes:
                    Unit.objects.filter(name=uname).update(serial_number=new)

            # TestLists
            lists_by_name = {}
            for list_name in sorted(plan_lists):
                lists_by_name[list_name] = self._ensure_test_list(
                    list_name, internal_user, counts, created_lists
                )

            # Tests + memberships
            tests_by_key = {}
            memberships = 0
            for list_name in sorted(plan_lists):
                tl = lists_by_name[list_name]
                for order, (metric, beam_label) in enumerate(
                    plan_lists[list_name], start=1
                ):
                    key = (list_name, metric, beam_label)
                    test, _ = self._ensure_test(
                        metric,
                        beam_label,
                        list_name[len(LIST_NAME_PREFIX) :],
                        internal_user,
                        counts,
                    )
                    tests_by_key[key] = test
                    _, mb_created = TestListMembership.objects.get_or_create(
                        test_list=tl,
                        test=test,
                        defaults={"order": order},
                    )
                    if mb_created:
                        memberships += 1
            counts["memberships"] = memberships

            # UTIs (+ per-unit tolerances) and UTCs
            for share, inventory in scans.items():
                unit = units[share]
                unit_name = machines[share]["unit_name"]
                # Decommissioned/research machines keep importing but opt out of
                # due-date scheduling (no overdue notices): device map
                # "auto_schedule: false".
                want_auto = bool(machines[share].get("auto_schedule", True))
                for check_type, beams in sorted(inventory.items()):
                    list_name = f"{LIST_NAME_PREFIX}{check_type}"
                    tl = lists_by_name[list_name]
                    for beam_label, (_, _, thresholds) in sorted(beams.items()):
                        for metric, threshold in sorted(thresholds.items()):
                            test = tests_by_key[(list_name, metric, beam_label)]
                            tol = self._ensure_tolerance(
                                threshold,
                                warn_fraction,
                                unit_name,
                                internal_user,
                                counts,
                            )
                            uti, created = UnitTestInfo.objects.get_or_create(
                                unit=unit,
                                test=test,
                                defaults={
                                    "tolerance": tol,
                                    "reference": ref,
                                    "active": True,
                                },
                            )
                            if created:
                                counts["utis"] = counts.get("utis", 0) + 1
                            elif uti.tolerance_id != (
                                tol.pk if tol else None
                            ) or uti.reference_id != (ref.pk if ref else None):
                                uti.tolerance = tol
                                uti.reference = ref
                                uti.save(update_fields=["tolerance", "reference"])

                    utc, utc_created = UnitTestCollection.objects.get_or_create(
                        unit=unit,
                        frequency=freq,
                        content_type_id=ContentType_id_testlist(),
                        object_id=tl.pk,
                        defaults={
                            "active": True,
                            "auto_schedule": want_auto,
                            "name": tl.name,
                        },
                    )
                    # The pump looks the UTC up by *name*; enforce name == list name.
                    # auto_schedule follows the device map (false = research/
                    # decommissioned machine: import but never schedule).
                    if (
                        utc.name != tl.name
                        or not utc.active
                        or utc.auto_schedule != want_auto
                    ):
                        utc.name = tl.name
                        utc.active = True
                        utc.auto_schedule = want_auto
                        utc.save(update_fields=["name", "active", "auto_schedule"])
                    if not want_auto and utc.due_date is not None:
                        # research/decommissioned machine: no due-date scheduling
                        utc.due_date = None
                        utc.save(update_fields=["due_date"])
                    if utc_created:
                        counts["utcs"] = counts.get("utcs", 0) + 1
                        utc.visible_to.set(groups)

        tol_count = len(counts.get("tolerances", set()) or [])
        self.stdout.write(
            self.style.SUCCESS(
                "Applied: "
                f"{counts.get('test_lists', 0)} test lists, "
                f"{counts.get('tests', 0)} tests, "
                f"{counts.get('memberships', 0)} memberships, "
                f"{counts.get('utis', 0)} UTIs, "
                f"{tol_count} tolerances, "
                f"{counts.get('utcs', 0)} UTCs, "
                f"{len(serial_changes)} serial updates."
            )
        )


def ContentType_id_testlist():
    """content_type pk for the TestList model (UTC generic FK target)."""
    from django.contrib.contenttypes.models import ContentType

    return ContentType.objects.get_for_model(TestList).pk
