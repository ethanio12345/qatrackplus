"""MPC Check.xml / UpgradeBackup scanner (change spc-engine, D4 / task 4.1).

Walks each machine's ``MPCChecks`` session directories and parses
``Check.xml`` (utf-8-sig — Varian writes a BOM) strictly read-only:

* ``IsBaseline=true`` marks the session that *established* a baseline →
  ``mpc_rebaseline`` event at that session's ``Date``;
* a ``BaselineUUID``/``BaselineDateTime`` transition between consecutive
  sessions of the same template means the machine was re-baselined →
  ``mpc_rebaseline`` event at the new ``BaselineDateTime`` (falls back to the
  session ``Date``);
* ``MPC/Archive/UpgradeBackup_*.zip`` names yield ``software_upgrade`` events
  dated from the first ``YYYY-MM-DD`` in the filename.

Incremental via a per-share state file (scanned session dir names + archive
names), so a nightly incremental pass touches seconds; ``--full`` rescans
everything with a ThreadPool (I/O-bound NFS reads parallelise well).

Events are deduplicated twice: the state file remembers scanned items, and
event creation is a get-or-create on (unit, date, type, source, check_type) —
a second scan is always a no-op.
"""

import json
import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from qatrack.qa.models import Unit
from qatrack.spc.models import SpcEvent
from qatrack.spc.services import event_scoping

logger = logging.getLogger("qatrack")

NS = {"mpc": "http://www.varian.com/MPC"}
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
COMPACT_DATE_RE = re.compile(r"(?<!\d)(20\d{6})(?=\d{6}(?:\.zip)?$|\d)")
ARCHIVE_RE = re.compile(r"UpgradeBackup_.*\.zip$", re.IGNORECASE)

# Real shares keep UpgradeBackup_*.zip in MPC/Checks (e.g. LA3's
# UpgradeBackup_20231120105129.zip); MPC/Archive holds weekly
# AppData_TDS_Output_MPC_Archive.zip rotations. Scan both.
ARCHIVE_DIRS = ("MPC/Archive", "MPC/Checks")


def date_from_name(name):
    """YYYY-MM-DD from an archive name — dashed or compact (20231120105129)."""
    match = DATE_RE.search(name)
    if match:
        return match.group(1)
    match = COMPACT_DATE_RE.search(name)
    if match:
        compact = match.group(1)
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return None


DEFAULT_STATE_DIR = Path(__file__).resolve().parents[3] / "spc_scan_state"
DEVICE_MAP = (
    Path(__file__).resolve().parents[2]
    / "qa"
    / "management"
    / "commands"
    / "mpc_device_map.yaml"
)


def parse_check_xml(path):
    """Extract baseline-relevant fields from a Check.xml (utf-8-sig)."""
    tree = ET.parse(str(path))  # ET handles the BOM via the declared encoding
    root = tree.getroot()

    def text(tag):
        node = root.find(f"mpc:{tag}", NS)
        if node is None:
            return None
        value = node.text
        return value.strip() if value else None

    template_node = root.find("mpc:Template", NS)
    template_id = None
    if template_node is not None:
        id_node = template_node.find("mpc:ID", NS)
        template_id = (
            id_node.text.strip() if id_node is not None and id_node.text else None
        )

    return {
        "date": text("Date"),
        "baseline_datetime": text("BaselineDateTime"),
        "baseline_uuid": text("BaselineUUID"),
        "is_baseline": (text("IsBaseline") or "").lower() == "true",
        "serial": text("MachineSerialNumber"),
        "template": template_id,
    }


def scan_share_sessions(mpcchecks_dir, state, parse=parse_check_xml, workers=32):
    """Parse new Check.xml session dirs for one share.

    ``state`` is the share's dict from the state file; scanned dir names are
    recorded in ``state["sessions"]``. Returns parsed dicts for ALL scanned
    sessions (new ones first-marked here); the caller decides which produce
    events. Full scans reuse the thread pool; incremental scans are the few
    new dirs only.
    """
    if not mpcchecks_dir.exists():
        return []
    scanned = set(state.setdefault("sessions", []))
    new_dirs = sorted(
        d
        for d in mpcchecks_dir.iterdir()
        if d.is_dir() and d.name not in scanned and (d / "Check.xml").exists()
    )
    if not new_dirs:
        return []

    with ThreadPoolExecutor(max_workers=workers) as pool:
        parsed = list(
            pool.map(lambda d: (d.name, _safe_parse(parse, d / "Check.xml")), new_dirs)
        )
    results = []
    for dirname, fields in parsed:
        if fields is None:
            # unparsable: mark scanned so we don't retry forever
            state["sessions"].append(dirname)
            continue
        fields["dir"] = dirname
        state["sessions"].append(dirname)
        results.append(fields)
    return results


def _safe_parse(parse, path):
    try:
        return parse(path)
    except Exception:
        logger.warning("Unparsable Check.xml: %s", path)
        return None


def detect_baseline_events(fields_by_share, serial_to_unit):
    """Turn parsed session fields into ``mpc_rebaseline`` event specs.

    ``fields_by_share``: list of parsed dicts (any order — sorted by date
    here). A transition in BaselineUUID (or BaselineDateTime) for a template,
    or an IsBaseline=true session, yields one event spec dict:
    ``{unit, date, type, source, check_type}``. Deduplication against the DB
    happens at creation; specs may repeat.
    """
    sessions = sorted(
        [f for f in fields_by_share if f.get("date")],
        key=lambda f: (f["date"], f.get("template") or "", f.get("dir") or ""),
    )
    last_baseline = {}  # template -> (baseline_uuid, baseline_datetime)
    specs = []
    for fields in sessions:
        template = fields.get("template") or "unknown"
        unit = serial_to_unit.get(fields.get("serial"))
        if unit is None:
            continue
        uuid_now = fields.get("baseline_uuid")
        dt_now = fields.get("baseline_datetime")

        if fields.get("is_baseline"):
            event_date = (dt_now or fields["date"])[:10]
            specs.append(_spec(unit, event_date, template))
            last_baseline[template] = (uuid_now, dt_now)
            continue

        if uuid_now and last_baseline.get(template, (None, None))[0] != uuid_now:
            event_date = (dt_now or fields["date"])[:10]
            specs.append(_spec(unit, event_date, template))
        if uuid_now:
            last_baseline[template] = (uuid_now, dt_now)

    return specs


def scan_share_archives(archive_dirs, state):
    """New UpgradeBackup_*.zip archive names across the machine's archive dirs."""
    seen = set(state.setdefault("archives", []))
    names = []
    for archive_dir in archive_dirs:
        if not archive_dir.exists():
            continue
        for p in sorted(archive_dir.iterdir()):
            if p.is_file() and ARCHIVE_RE.search(p.name) and p.name not in seen:
                names.append(p.name)
    state["archives"].extend(names)
    return names


def _spec(unit, date, template):
    return {
        "unit": unit,
        "date": date,
        "type": SpcEvent.TYPE_MPC_REBASELINE,
        "source": SpcEvent.SOURCE_CHECK_XML,
        "check_type": (template or "")[:100],
    }


class Scanner:
    """Share-walking facade used by the management command."""

    def __init__(
        self, device_map_path=DEVICE_MAP, state_dir=DEFAULT_STATE_DIR, workers=32
    ):
        with open(device_map_path) as f:
            self.cfg = yaml.safe_load(f)
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.workers = workers
        self.machines = {
            share: m
            for share, m in self.cfg.get("machines", {}).items()
            if isinstance(m, dict)
            and m.get("serial")
            and m.get("mode", "recurring") in ("recurring", "research")
        }

    def state_path(self, share):
        return self.state_dir / f"{share}.json"

    def load_state(self, share):
        path = self.state_path(share)
        if path.exists():
            return json.loads(path.read_text())
        return {}

    def save_state(self, share, state):
        self.state_path(share).write_text(json.dumps(state, indent=1, sort_keys=True))

    def share_dirs(self, share, mcfg):
        root = mcfg.get(
            "root_override", self.cfg.get("share_root", "/mnt/va_transfer_ro")
        )
        base = Path(root) / share / "TDS" / f"H19{mcfg['serial']}"
        archive_dirs = [base / d for d in ARCHIVE_DIRS]
        return base / "MPCChecks", archive_dirs

    def units_for_share(self, mcfg):
        """Unit for this share's serial (device-map unit_name first)."""
        return (
            Unit.objects.filter(name=mcfg.get("unit_name")).first()
            or Unit.objects.filter(serial_number__endswith=mcfg["serial"]).first()
        )

    def scan(self, shares=None, full=False, dry_run=False, stdout=None):
        """Scan shares; create events unless ``dry_run``. Returns a summary."""
        created = 0
        summary = []
        for share, mcfg in sorted(self.machines.items()):
            if shares and share not in shares:
                continue
            state = self.load_state(share)
            if full:
                state = {}
            unit = self.units_for_share(mcfg)
            serial_to_unit = {mcfg["serial"]: unit} if unit is not None else {}
            checks_dir, archive_dirs = self.share_dirs(share, mcfg)

            sessions = scan_share_sessions(checks_dir, state, workers=self.workers)
            baseline_specs = detect_baseline_events(sessions, serial_to_unit)

            upgrade_specs = []
            for name in scan_share_archives(archive_dirs, state):
                archive_date = date_from_name(name)
                if archive_date and unit is not None:
                    upgrade_specs.append(
                        {
                            "unit": unit,
                            "date": archive_date,
                            "type": SpcEvent.TYPE_SOFTWARE_UPGRADE,
                            "source": SpcEvent.SOURCE_UPGRADE_BACKUP,
                            "check_type": "",
                        }
                    )

            new_events = 0
            if not dry_run:
                for spec in baseline_specs + upgrade_specs:
                    _event, was_created = SpcEvent.objects.get_or_create(
                        unit=spec["unit"],
                        date=spec["date"],
                        type=spec["type"],
                        source=spec["source"],
                        check_type=spec["check_type"],
                        defaults={"status": SpcEvent.STATUS_CONFIRMED},
                    )
                    new_events += int(was_created)
                    if was_created and spec["type"] == SpcEvent.TYPE_MPC_REBASELINE:
                        # scope to the template family's series (A3): a
                        # re-baseline of one MPC check is not machine-wide
                        event_scoping.scope_event(_event)
                self.save_state(share, state)
            created += new_events
            summary.append(
                f"  {share}: {len(sessions)} new sessions, "
                f"{len(baseline_specs)} rebaseline + {len(upgrade_specs)} upgrade"
                f"{' (dry-run)' if dry_run else ''} -> {new_events} events created"
            )
            if stdout is not None:
                stdout.write(summary[-1])

        return {"events_created": created, "summary": summary}
