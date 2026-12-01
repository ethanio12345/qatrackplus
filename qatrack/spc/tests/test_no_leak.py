"""No-leak regression tests for the MPC leaf list (change spc-engine, 2.6).

The ``MPC Leaf Checks: Collimation Devices`` list is a data sink for the SPC
engine, not a clinical QA suite. The specs require that adding it does not
alter any existing report. Its non-appearance rests on three mechanisms:

* the list name deliberately does NOT start with ``"MPC: "`` (daily bundle
  resolver), ``"Daily Constancy"`` (constancy resolver) or any periodic
  prefix (``3.Sim.CT.``, ``3.Sim.MRI.``, ``5.Tmt.HDR.``);
* its UTCs use the non-canonical ``Other`` frequency, absent from the archive
  and periodic frequency lists;
* its UTCs have ``auto_schedule=False``, so scheduling never assigns them a
  due date (the compliance Due & Overdue rows filter on ``due_date``).

These tests pin all five selection rules with a *data-bearing* leaf UTC so a
future broadening of any rule (e.g. a looser ``MPC`` prefix or adding
``Other`` to an archive-frequency tuple) fails loudly here.
"""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from qatrack.qa import models
from qatrack.qa.tests import utils
from qatrack.reports.qa_selection import previous_month_window, select_archive_utcs
from qatrack.reports.qc.compliance import due_overdue_rows
from qatrack.reports.qc.daily_bundle import resolve_mpc_utcs
from qatrack.reports.qc.scope import daily_constancy_utcs, periodic_utcs
from qatrack.units.models import UnitType

LEAF_LIST_NAME = "MPC Leaf Checks: Collimation Devices"
LINAC_TYPE = "TrueBeam"


def _freq(name):
    freq, _ = models.Frequency.objects.get_or_create(
        name=name,
        defaults={
            "slug": name.lower().replace(" ", "_"),
            "nominal_interval": 1,
            "window_end": 1,
            "recurrences": "",
        },
    )
    return freq


def _linac(name="linac"):
    tipe, _ = UnitType.objects.get_or_create(name=LINAC_TYPE)
    return utils.create_unit(name=name, tipe=tipe)


def _tli(utc, when=None):
    return utils.create_test_list_instance(
        unit_test_collection=utc, work_completed=when or timezone.now()
    )


class LeafNoLeakBase(TestCase):
    """Seed one linac with a leaf UTC and comparable control UTCs."""

    @classmethod
    def setUpTestData(cls):
        cls.unit = _linac()
        leaf_list = utils.create_test_list(name=LEAF_LIST_NAME)
        cls.leaf_utc = utils.create_unit_test_collection(
            unit=cls.unit,
            frequency=_freq("Other"),
            test_collection=leaf_list,
            null_frequency=False,
        )
        cls.leaf_utc.auto_schedule = False
        cls.leaf_utc.save()
        # The leaf UTC has data — exclusions must not rest on emptiness.
        _tli(cls.leaf_utc)
        # Control aggregate MPC suite the daily bundle MUST still see.
        cls.mpc_utc = utils.create_unit_test_collection(
            unit=cls.unit,
            frequency=_freq("Daily"),
            test_collection=utils.create_test_list(name="MPC: Beam Checks"),
        )
        cls.mpc_utc.save()  # denormalise name from the list
        _tli(cls.mpc_utc)


class TestDailyBundleResolver(LeafNoLeakBase):
    def test_leaf_utc_absent(self):
        pks = list(resolve_mpc_utcs(self.unit).values_list("pk", flat=True))
        assert self.leaf_utc.pk not in pks

    def test_aggregate_mpc_utc_present(self):
        assert self.mpc_utc.pk in list(
            resolve_mpc_utcs(self.unit).values_list("pk", flat=True)
        )


class TestArchiveSelection(LeafNoLeakBase):
    def test_leaf_utc_absent_despite_data_in_window(self):
        start, end = previous_month_window(timezone.now())
        _tli(self.leaf_utc, when=start + timedelta(days=3))
        pks = list(select_archive_utcs(start, end).values_list("pk", flat=True))
        assert self.leaf_utc.pk not in pks

    def test_archive_includes_other_frequency_never(self):
        """'Other' must stay out of the canonical archive frequencies."""
        from qatrack.reports.qa_selection import DEFAULT_ARCHIVE_FREQUENCIES

        assert "Other" not in DEFAULT_ARCHIVE_FREQUENCIES


class TestComplianceDueOverdue(LeafNoLeakBase):
    def test_leaf_utc_absent(self):
        names = {row["list"] for row in due_overdue_rows()}
        assert LEAF_LIST_NAME not in names

    def test_leaf_utc_never_scheduled(self):
        """auto_schedule=False is the mechanism; pin it on every leaf UTC."""
        leaf = models.UnitTestCollection.objects.filter(name=LEAF_LIST_NAME)
        assert leaf.exists()
        assert not leaf.filter(auto_schedule=True).exists()
        assert not leaf.exclude(due_date=None).exists()


class TestDailyConstancyScope(LeafNoLeakBase):
    def test_leaf_utc_absent(self):
        pairs = daily_constancy_utcs()
        utc_pks = {utc.pk for _unit, utc in pairs}
        assert self.leaf_utc.pk not in utc_pks


class TestPeriodicScope(LeafNoLeakBase):
    def test_leaf_utc_absent_despite_data(self):
        utc_pks = {utc.pk for utc in periodic_utcs()}
        assert self.leaf_utc.pk not in utc_pks

    def test_periodic_prefixes_cannot_catch_leaf_name(self):
        from qatrack.reports.qc.scope import PERIODIC_LIST_PREFIXES

        assert not any(LEAF_LIST_NAME.startswith(p) for p in PERIODIC_LIST_PREFIXES)
