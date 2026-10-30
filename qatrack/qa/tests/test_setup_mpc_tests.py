"""Tests for the setup_mpc_tests command (MPC / QCPump integration).

The slug convention and filename parsing here are load-bearing: the QCPump
MPC pump resolves Tests by slug and Units by serial number. These tests pin
parity with qcpump v0.3.17 conventions and exercise the command against a
synthetic TDS share.
"""

from pathlib import Path

import yaml
from django.core.management import call_command
from django.test import TestCase

from qatrack.qa import models
from qatrack.qa.management.commands.setup_mpc_tests import (
    BEAM_CHECKS,
    COLL_DEVICES_CHECKS,
    ENH_COUCH_CHECKS,
    ENH_MLC_CHECKS,
    GEOMETRY_CHECKS,
    _pretty_metric,
    mpc_slugify,
    parse_mpc_dirname,
    template_group,
)
from qatrack.qa.tests.utils import create_frequency, create_unit


class TestSlugParity(TestCase):
    """mpc_slugify must reproduce the pump's slugs byte-for-byte."""

    def test_beam_metrics(self):
        # values observed from the live pump smoke test (2026-10-30)
        assert mpc_slugify("BeamGroup/BeamOutputChange [%]_10FFF") == (
            "beamgroup_beamoutputchange_per_10fff"
        )
        assert mpc_slugify("BeamGroup/BeamCenterShift [mm]_10X") == (
            "beamgroup_beamcentershift_mm_10x"
        )
        assert mpc_slugify("BeamGroup/BeamUniformityChange [%]_6FFF") == (
            "beamgroup_beamuniformitychange_per_6fff"
        )

    def test_geometry_metrics(self):
        assert mpc_slugify("IsoCenterGroup/IsoCenterSize [mm]_6X") == (
            "isocentergroup_isocentersize_mm_6x"
        )
        assert mpc_slugify(
            "CollimationDevicesGroup/JawMaxParallelismX1 [\u00b0]_6X"
        ) == ("collimationdevicesgroup_jawmaxparallelismx1_deg_6x")

    def test_leading_digit_gets_underscore(self):
        # gantry-angle prefixed collimation rows (e.g. "0-MLCMaxOffsetA [mm]")
        assert mpc_slugify("0-MLCMaxOffsetA [mm]_6X") == "_0_mlcmaxoffseta_mm_6x"

    def test_double_underscore_collapsed(self):
        assert mpc_slugify("A//B [%]_6X") == "a_b_per_6x"


class TestParseMPCDirname(TestCase):
    def test_modern_format(self):
        meta = parse_mpc_dirname(
            "NDS-WKS-SN6713-2026-10-30-06-51-47-0001-BeamCheckTemplate10x"
        )
        assert meta["serial_no"] == "6713"
        assert meta["template"] == "BeamCheckTemplate"
        assert meta["beam_label"] == "10X"

    def test_modern_fff(self):
        meta = parse_mpc_dirname(
            "NDS-WKS-SN6713-2026-10-30-06-51-47-0000-BeamCheckTemplate6xFFF"
        )
        assert meta["beam_label"] == "6FFF"

    def test_modern_hdtse(self):
        meta = parse_mpc_dirname(
            "NDS-WKS-SN1182-2019-01-02-07-10-00-0004-BeamCheckTemplate6eHDTSE"
        )
        assert meta["beam_label"] == "6HDTSE"

    def test_modern_enhanced_couch(self):
        meta = parse_mpc_dirname(
            "NDS-WKS-SN6713-2026-10-30-06-51-47-0003-GeometryCheckTemplate6xMVkVEnhancedCouch"
        )
        assert meta["template"] == "GeometryCheckTemplate"
        # NB: the pump's own regex lets hdtse swallow the "E" of "Enhanced"
        # ([HDTSE]+ matches before [EnhancedCouch]+ is tried) — this port is
        # deliberately identical; slugs only depend on serial/template/beam.
        assert meta["beam_label"] == "6X"

    def test_old_format(self):
        meta = parse_mpc_dirname("NDS-WKS-SN2972-2017-08-02-07-14-11-0000-6x-Beam")
        assert meta["serial_no"] == "2972"
        assert meta["template"] == "Beam"
        assert meta["beam_label"] == "6X"

    def test_kv_image_check_unparsable(self):
        assert (
            parse_mpc_dirname(
                "NDS-WKS-SN6406-2024-03-22-13-34-11-0001-KVSCheckTemplate"
            )
            is None
        )


class TestTemplateGroup(TestCase):
    def test_classification(self):
        # BCHC patch: template-family buckets (mirrors the patched pump)
        assert template_group("BeamCheckTemplate10x") == BEAM_CHECKS
        assert template_group("GeometryCheckTemplate6xMVkV") == GEOMETRY_CHECKS
        assert (
            template_group("GeometryCheckTemplate6xMVkVEnhancedCouch")
            == ENH_COUCH_CHECKS
        )
        assert (
            template_group("GeometryCheckTemplate6xMVEnhancedCouch") == ENH_COUCH_CHECKS
        )
        assert (
            template_group("CollimationDevicesCheckTemplate6x") == COLL_DEVICES_CHECKS
        )
        assert template_group("MLCCheckTemplate6xEnhancedMLC") == ENH_MLC_CHECKS


class TestPrettyMetric(TestCase):
    def test_units_and_camel_case(self):
        assert (
            _pretty_metric("BeamGroup/BeamOutputChange [%]") == "Beam Output Change (%)"
        )
        assert (
            _pretty_metric("IsoCenterGroup/IsoCenterSize [mm]")
            == "Iso Center Size (mm)"
        )
        assert (
            _pretty_metric(
                "CollimationDevicesGroup/JawsParallelismGroup/JawMaxParallelismX1 [\u00b0]"
            )
            == "Jaws Parallelism Group Jaw Max Parallelism X1 (\u00b0)"
        )

    def test_multi_segment_names_are_unique_per_position(self):
        # regression: last-segment-only names collided across JawsPosition0..N
        a = _pretty_metric("CollimationDevicesGroup/JawsGroup/JawsPosition0/JawX1 [mm]")
        b = _pretty_metric("CollimationDevicesGroup/JawsGroup/JawsPosition1/JawX1 [mm]")
        assert a == "Jaws Group Jaws Position 0 Jaw X1 (mm)"
        assert b == "Jaws Group Jaws Position 1 Jaw X1 (mm)"
        assert a != b

    def test_mlc_acronym_split(self):
        assert _pretty_metric("CollimationGroup/MLCGroup/MLCMaxOffsetA [mm]") == (
            "MLC Group MLC Max Offset A (mm)"
        )


class TestSetupMPCCommand(TestCase):
    """Run the command against a synthetic TDS share and check the DB objects."""

    def _make_share(self, root: Path, serial: str = "TEST99"):
        """Two beams + one aborted run + one stray KVS run + one empty run."""
        checks = root / "M1" / "TDS" / f"H{serial}" / "MPCChecks"
        header = "Name [Unit], Value, Threshold, Evaluation Result\n"
        rows_6x = (
            header
            + "BeamGroup/BeamOutputChange [%], 0.5, 2, Pass\n"
            + "BeamGroup/BeamUniformityChange [%], 0.2, 2, Pass\n"
            + "BeamGroup/BeamCenterShift [mm], 0.1, 0.5, Pass\n"
        )
        rows_10fff = (
            header
            + "BeamGroup/BeamOutputChange [%], 1.5, 2, Pass\n"
            + "BeamGroup/BeamUniformityChange [%], 0.3, 2, Pass\n"
            + "BeamGroup/BeamCenterShift [mm], 0.2, 0.5, Pass\n"
        )
        (
            checks / f"NDS-WKS-SN{serial}-2026-01-02-06-50-00-0000-BeamCheckTemplate6x"
        ).mkdir(parents=True)
        (
            checks
            / f"NDS-WKS-SN{serial}-2026-01-02-06-50-00-0000-BeamCheckTemplate6x"
            / "Results.csv"
        ).write_text(rows_6x)
        d10 = (
            checks
            / f"NDS-WKS-SN{serial}-2026-01-02-06-50-00-0001-BeamCheckTemplate10xFFF"
        )
        d10.mkdir(parents=True)
        (d10 / "Results.csv").write_text(rows_10fff)
        # aborted newest run for 6x (no Results.csv) -> fallback to Jan 2
        (
            checks / f"NDS-WKS-SN{serial}-2026-01-03-06-55-00-0000-BeamCheckTemplate6x"
        ).mkdir(parents=True)
        # stray KVS run (parses not at all)
        dkv = checks / f"NDS-WKS-SN{serial}-2026-01-02-06-50-00-0002-KVSCheckTemplate"
        dkv.mkdir(parents=True)
        (dkv / "Results.csv").write_text(header + "KVGroup/Something, 1, 1, Pass\n")
        return checks.parent.parent

    def test_apply_creates_objects(self, tmp_path=None):
        import tempfile

        serial = "TEST99"
        tmp = Path(tempfile.mkdtemp())
        self._make_share(tmp, serial)
        # the command's category fallback ladder expects >= 1 category (as in prod)
        from qatrack.qa.tests.utils import create_category

        create_category(name="uncategorised", slug="uncategorised")

        unit = create_unit(name="MPC Test Linac")
        create_frequency(name="Daily", slug="daily")

        device_map = tmp / "device_map.yaml"
        device_map.write_text(
            yaml.safe_dump(
                {
                    "share_root": str(tmp),
                    "warn_fraction": 0.75,
                    "frequency": "Daily",
                    "machines": {
                        "M1": {
                            "unit_name": unit.name,
                            "serial": serial,
                            "mode": "recurring",
                        },
                    },
                }
            )
        )

        call_command(
            "setup_mpc_tests",
            "--apply",
            "--device-map",
            str(device_map),
            verbosity=0,
        )

        # serial fix applied
        unit.refresh_from_db()
        assert unit.serial_number == serial

        # one list, name == slug source, UTC named identically
        tl = models.TestList.objects.get(slug="mpc_beam_checks")
        assert tl.name == "MPC: Beam Checks"
        from django.contrib.contenttypes.models import ContentType

        utc = models.UnitTestCollection.objects.get(
            unit=unit,
            content_type=ContentType.objects.get_for_model(models.TestList),
            object_id=tl.pk,
        )
        assert utc.name == tl.name
        assert utc.active and utc.auto_schedule
        assert utc.frequency.slug == "daily"

        # 6 tests (3 metrics x 2 beams)
        slugs = set(
            models.TestListMembership.objects.filter(test_list=tl).values_list(
                "test__slug", flat=True
            )
        )
        assert slugs == {
            "beamgroup_beamoutputchange_per_6x",
            "beamgroup_beamuniformitychange_per_6x",
            "beamgroup_beamcentershift_mm_6x",
            "beamgroup_beamoutputchange_per_10fff",
            "beamgroup_beamuniformitychange_per_10fff",
            "beamgroup_beamcentershift_mm_10fff",
        }
        assert all(t.type == "simple" for t in tl.tests.all())

        # UTIs with file-derived tolerances: action = 2 (output/uniformity),
        # warn = 1.5; action = 0.5 (center), warn = 0.375
        utis = models.UnitTestInfo.objects.filter(
            unit=unit,
            test__testlistmembership__test_list=tl,
        ).distinct()
        assert utis.count() == 6
        by_slug = {uti.test.slug: uti for uti in utis}
        out = by_slug["beamgroup_beamoutputchange_per_6x"].tolerance
        assert out.type == "absolute"
        assert out.act_high == 2
        assert out.tol_high == 1.5
        assert out.act_low == -2
        cen = by_slug["beamgroup_beamcentershift_mm_10fff"].tolerance
        assert cen.act_high == 0.5
        assert cen.tol_high == 0.375

        # KVS metric must not have created a test
        assert not models.Test.objects.filter(slug__contains="kvgroup")

    def test_dry_run_writes_nothing(self):
        import tempfile

        serial = "TEST98"
        tmp = Path(tempfile.mkdtemp())
        self._make_share(tmp, serial)
        unit = create_unit(name="MPC Dry Run Linac")
        create_frequency(name="Daily", slug="daily")

        device_map = tmp / "device_map.yaml"
        device_map.write_text(
            yaml.safe_dump(
                {
                    "share_root": str(tmp),
                    "warn_fraction": 0.75,
                    "frequency": "Daily",
                    "machines": {
                        "M1": {
                            "unit_name": unit.name,
                            "serial": serial,
                            "mode": "recurring",
                        },
                    },
                }
            )
        )
        call_command("setup_mpc_tests", "--device-map", str(device_map), verbosity=0)
        unit.refresh_from_db()
        assert unit.serial_number != serial
        assert models.TestList.objects.filter(slug="mpc_beam_checks").count() == 0
