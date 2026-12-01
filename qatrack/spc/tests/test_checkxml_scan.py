"""Fixture-based scanner tests (change spc-engine 4.1).

Synthetic Check.xml sets in a temp dir: baseline establishment, UUID
transitions, upgrade archives, state-file incremental behaviour, and the
"second scan is a no-op" guarantee. No shares touched.
"""

import json
from pathlib import Path

from django.test import TestCase

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services.checkxml_scan import (
    Scanner,
    detect_baseline_events,
    parse_check_xml,
)

CHECK_TEMPLATE = (
    '<?xml version="1.0" encoding="utf-8"?><Check xmlns:i="http://www.w3.org/2001/'
    'XMLSchema-instance" xmlns="http://www.varian.com/MPC">'
    "<BaselineDateTime>{baseline_dt}</BaselineDateTime>"
    "<BaselineUUID>{baseline_uuid}</BaselineUUID>"
    "<Date>{date}</Date><IsBaseline>{is_baseline}</IsBaseline>"
    "<MachineSerialNumber>{serial}</MachineSerialNumber>"
    '<Template i:type="GeometryCheckTemplate"><ID>{template}</ID></Template>'
    "<UUID>{uuid}</UUID></Check>"
)


def _write_session(root, share_serial, template, name, **fields):
    session = root / name
    session.mkdir(parents=True)
    xml = CHECK_TEMPLATE.format(
        serial=share_serial,
        template=template,
        uuid=fields.get("uuid", f"check-{name}"),
        is_baseline=fields.get("is_baseline", "false"),
        baseline_uuid=fields.get("baseline_uuid", ""),
        baseline_dt=fields.get("baseline_dt", ""),
        date=fields["date"],
    )
    (session / "Check.xml").write_bytes(b"\xef\xbb\xbf" + xml.encode("utf-8"))
    return session


def _write_upgrade(root, name):
    root.mkdir(parents=True, exist_ok=True)
    archive = root / name
    archive.write_bytes(b"zip-placeholder")  # never opened


class TestParseCheckXml(TestCase):
    def test_parses_bom_and_fields(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            session = _write_session(
                Path(tmp),
                "6713",
                "GeometryCheckTemplate6xMVkV",
                "S1",
                date="2026-02-06T09:00:00+11:00",
                baseline_uuid="abc-123",
                baseline_dt="2026-02-06T08:00:00+11:00",
                is_baseline="true",
            )
            fields = parse_check_xml(session / "Check.xml")
        assert fields["serial"] == "6713"
        assert fields["template"] == "GeometryCheckTemplate6xMVkV"
        assert fields["is_baseline"] is True
        assert fields["baseline_uuid"] == "abc-123"
        assert fields["date"] == "2026-02-06T09:00:00+11:00"


class TestDetectBaselineEvents(TestCase):
    def test_is_baseline_true_creates_event(self):
        fields = [
            {
                "date": "2026-02-06T09:00:00+11:00",
                "is_baseline": True,
                "baseline_uuid": "u1",
                "baseline_dt": "2026-02-06T08:00:00+11:00",
                "template": "T1",
                "serial": "6713",
            }
        ]
        specs = detect_baseline_events(fields, {"6713": "UNIT"})
        assert len(specs) == 1
        assert specs[0]["date"] == "2026-02-06"  # BaselineDateTime wins
        assert specs[0]["type"] == models.SpcEvent.TYPE_MPC_REBASELINE

    def test_uuid_transition_creates_event(self):
        fields = [
            {
                "date": "2026-01-01T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": "u1",
                "baseline_dt": "2026-01-01T08:00:00+11:00",
                "template": "T1",
                "serial": "6713",
            },
            {
                "date": "2026-02-07T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": "u1",
                "baseline_dt": "2026-01-01T08:00:00+11:00",
                "template": "T1",
                "serial": "6713",
            },
            {
                "date": "2026-02-08T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": "u2",
                "baseline_dt": "2026-02-08T07:00:00+11:00",
                "template": "T1",
                "serial": "6713",
            },
        ]
        specs = detect_baseline_events(fields, {"6713": "UNIT"})
        assert [s["date"] for s in specs] == ["2026-01-01", "2026-02-08"]

    def test_stable_uuid_first_sighting_is_an_event(self):
        """The first sighting of a baseline UUID dates the current baseline
        era (from BaselineDateTime) — how partial history recovers an
        earlier baseline. The second session with the same UUID adds nothing."""
        fields = [
            {
                "date": "2026-01-01T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": "u1",
                "baseline_dt": "2026-01-01T08:00:00+11:00",
                "template": "T1",
                "serial": "6713",
            },
            {
                "date": "2026-03-01T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": "u1",
                "baseline_dt": "2026-01-01T08:00:00+11:00",
                "template": "T1",
                "serial": "6713",
            },
        ]
        specs = detect_baseline_events(fields, {"6713": "UNIT"})
        assert len(specs) == 1
        assert specs[0]["date"] == "2026-01-01"

    def test_no_baseline_no_event(self):
        fields = [
            {
                "date": "2026-01-01T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": None,
                "baseline_dt": None,
                "template": "T1",
                "serial": "6713",
            }
        ]
        assert detect_baseline_events(fields, {"6713": "UNIT"}) == []

    def test_unknown_serial_skipped(self):
        fields = [
            {
                "date": "2026-01-01T09:00:00+11:00",
                "is_baseline": True,
                "baseline_uuid": "u1",
                "baseline_dt": None,
                "template": "T1",
                "serial": "9999",
            }
        ]
        assert detect_baseline_events(fields, {"6713": "UNIT"}) == []

    def test_templates_tracked_independently(self):
        """A re-baseline of template B does not fire for template A; each
        template's first sighting is its own baseline era start."""
        fields = [
            {
                "date": "2026-01-01T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": "uA",
                "baseline_dt": "2026-01-01T08:00:00+11:00",
                "template": "A",
                "serial": "6713",
            },
            {
                "date": "2026-02-01T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": "uB",
                "baseline_dt": "2026-02-01T08:00:00+11:00",
                "template": "B",
                "serial": "6713",
            },
            {
                "date": "2026-03-01T09:00:00+11:00",
                "is_baseline": False,
                "baseline_uuid": "uA2",
                "baseline_dt": "2026-03-01T08:00:00+11:00",
                "template": "A",
                "serial": "6713",
            },
        ]
        specs = detect_baseline_events(fields, {"6713": "UNIT"})
        assert len(specs) == 3
        assert [s["check_type"] for s in specs] == ["A", "B", "A"]
        assert [s["date"] for s in specs] == [
            "2026-01-01",
            "2026-02-01",
            "2026-03-01",
        ]


class TestScannerEndToEnd(TestCase):
    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.unit = qa_utils.create_unit(name="LA524")
        self.unit.serial_number = "6713"
        self.unit.save()
        self.state_dir = self.root / "state"

        # one machine in a minimal device map — root must point at the FIXTURE
        # tree (never the real /mnt/va_transfer_ro)
        self.shares_root = self.root / "va_transfer_ro"
        self.map_path = self.root / "device_map.yaml"
        self.map_path.write_text(
            f"share_root: {self.shares_root}\n"
            "machines:\n"
            "  LA5:\n    unit_name: LA524\n    serial: '6713'\n    mode: recurring\n"
        )
        self.checks = self.shares_root / "LA5" / "TDS" / "H196713" / "MPCChecks"
        # real shares keep UpgradeBackup zips in MPC/Checks; MPC/Archive holds
        # the weekly rotations (no UpgradeBackup names there)
        self.archive_dir = (
            self.shares_root / "LA5" / "TDS" / "H196713" / "MPC" / "Checks"
        )
        self.rotation_dir = (
            self.shares_root / "LA5" / "TDS" / "H196713" / "MPC" / "Archive"
        )

        # history: establish baseline, stable, re-baseline (the LA5 2026-02-06
        # style event), stable
        _write_session(
            self.checks,
            "6713",
            "GeometryCheckTemplate6xMVkV",
            "S1",
            date="2026-01-05T09:00:00+11:00",
        )
        _write_session(
            self.checks,
            "6713",
            "GeometryCheckTemplate6xMVkV",
            "S2",
            date="2026-02-06T09:00:00+11:00",
            is_baseline="true",
            baseline_uuid="b1",
            baseline_dt="2026-02-06T08:00:00+11:00",
        )
        _write_session(
            self.checks,
            "6713",
            "GeometryCheckTemplate6xMVkV",
            "S3",
            date="2026-02-07T09:00:00+11:00",
            baseline_uuid="b1",
            baseline_dt="2026-02-06T08:00:00+11:00",
        )
        _write_session(
            self.checks,
            "6713",
            "GeometryCheckTemplate6xMVkV",
            "S4",
            date="2026-10-30T09:00:00+11:00",
            baseline_uuid="b2",
            baseline_dt="2026-10-30T08:00:00+11:00",
        )
        # LA3-style compact timestamp, in the real location
        _write_upgrade(self.archive_dir, "UpgradeBackup_20231120105129.zip")
        # a weekly rotation that must NOT produce an upgrade event
        self.rotation_dir.mkdir(parents=True)
        _write_upgrade(
            self.rotation_dir,
            "2024-12-06-T-23-30-26-AppData_TDS_Output_MPC_Archive.zip",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _scan(self, full=False, dry_run=False):
        scanner = Scanner(
            device_map_path=self.map_path, state_dir=self.state_dir, workers=4
        )
        return scanner.scan(full=full, dry_run=dry_run)

    def test_creates_expected_events(self):
        result = self._scan()
        assert result["events_created"] == 3  # 2 rebaselines + 1 upgrade
        events = models.SpcEvent.objects.order_by("date")
        assert events.count() == 3
        assert events[0].type == models.SpcEvent.TYPE_SOFTWARE_UPGRADE
        assert str(events[0].date) == "2023-11-20"  # compact timestamp parsed
        assert events[0].unit_id == self.unit.pk
        rebaselines = events.filter(type=models.SpcEvent.TYPE_MPC_REBASELINE)
        assert sorted(str(e.date) for e in rebaselines) == ["2026-02-06", "2026-10-30"]
        assert all(e.source == models.SpcEvent.SOURCE_CHECK_XML for e in rebaselines)
        assert all(e.status == models.SpcEvent.STATUS_CONFIRMED for e in rebaselines)
        assert rebaselines.first().check_type == "GeometryCheckTemplate6xMVkV"

    def test_second_scan_is_noop(self):
        self._scan()
        result = self._scan()  # state file: nothing new
        assert result["events_created"] == 0
        assert models.SpcEvent.objects.count() == 3

    def test_incremental_picks_up_new_session_only(self):
        self._scan()
        _write_session(
            self.checks,
            "6713",
            "GeometryCheckTemplate6xMVkV",
            "S5",
            date="2026-11-02T09:00:00+11:00",
            baseline_uuid="b3",
            baseline_dt="2026-11-02T08:00:00+11:00",
        )
        result = self._scan()
        assert result["events_created"] == 1
        assert models.SpcEvent.objects.filter(date="2026-11-02").exists()

    def test_dry_run_creates_nothing(self):
        result = self._scan(dry_run=True)
        assert result["events_created"] == 0
        assert models.SpcEvent.objects.count() == 0
        assert not (self.state_dir / "LA5.json").exists()  # state untouched

    def test_full_rescan_dedupes_in_db(self):
        self._scan()
        result = self._scan(full=True)  # rescans everything, DB dedup holds
        assert result["events_created"] == 0
        assert models.SpcEvent.objects.count() == 3

    def test_state_file_contents(self):
        self._scan()
        state = json.loads((self.state_dir / "LA5.json").read_text())
        assert len(state["sessions"]) == 4
        assert len(state["archives"]) == 1


class TestStatePersistence(TestCase):
    def test_unparsable_checkxml_marked_scanned(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "BAD"
            bad.mkdir()
            (bad / "Check.xml").write_bytes(b"\xef\xbb\xbf not xml at all <")
            state = {}
            # scan_share_sessions with a parser that raises on bad input
            from qatrack.spc.services.checkxml_scan import scan_share_sessions

            def exploding_parse(path):
                raise ValueError("boom")

            results = scan_share_sessions(root, state, parse=exploding_parse, workers=1)
            assert results == []
            assert state["sessions"] == ["BAD"]  # not retried forever
