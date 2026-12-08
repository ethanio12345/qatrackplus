"""Unit representative-board tests (change spc-clinical-boards, task 2.7).

The unit view renders per-energy × instrument rows with typical/unusual
verdicts from the stored EWMA chain, shows stale instruments with their
as-of date, and the array-vs-MPC agreement row when the unit has MPC beam
checks (an MPC-attributed test list puts the series in the MPC lane).
"""

import datetime

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.text import slugify

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.tests.test_representative import _chain


def _unit(name="Board: H200009"):
    tipe = qa_utils.create_unit_type(name="TrueBeam")
    return qa_utils.create_unit(name=name, tipe=tipe)


def _series(unit, name, tier="daily", energy="6MV"):
    test = qa_utils.create_test(name=name)
    return models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=tier,
        energy=energy,
    )


def _typical_chain(series, days_ago=0):
    """20-step ±0.1 residual chain ending `days_ago` days ago (innovation 1)."""
    entries = [(100.0, 100.0)]
    for _ in range(19):
        entries.append((entries[-1][1] + 0.1, entries[-1][1] + 0.1))
    base = timezone_now() - datetime.timedelta(days=len(entries) + days_ago)
    _chain(series, entries, base=base)


def timezone_now():
    from django.utils import timezone

    return timezone.now()


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestUnitBoard(TestCase):
    """The unit view's representative-output panel."""

    @classmethod
    def setUpTestData(cls):
        cls.unit = _unit()
        # 6MV chamber: typical (innovation 1.0)
        cls.rep6 = _series(cls.unit, "6MV Chamber Output", energy="6MV")
        _typical_chain(cls.rep6)
        # 10MV chamber: unusual — last reading 3.0 above expected
        cls.rep10 = _series(cls.unit, "10MV Chamber Output", energy="10MV")
        entries = [(200.0, 200.0)]
        for _ in range(19):
            entries.append((entries[-1][1] + 0.1, entries[-1][1] + 0.1))
        entries.append((entries[-1][1] + 3.0, entries[-1][1] + 3.0))
        _chain(cls.rep10, entries)
        # daily-constancy instrument stale: last reading 12 days ago
        cls.stale = _series(cls.unit, "Daily kV Dose Output", energy="")
        _typical_chain(cls.stale, days_ago=12)

        cls.user = User.objects.create_user("boardview", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )

    def setUp(self):
        for key in (
            "spc_lane_series_pks:clinical",
            "spc_lane_series_pks:mpc",
            "spc_unit_board_context:%d:%s" % (self.unit.pk, slugify(self.unit.name)),
        ):
            cache.delete(key)
        self.client.force_login(self.user)

    def tearDown(self):
        for key in (
            "spc_lane_series_pks:clinical",
            "spc_lane_series_pks:mpc",
            "spc_unit_board_context:%d:%s" % (self.unit.pk, slugify(self.unit.name)),
        ):
            cache.delete(key)

    def _get(self):
        response = self.client.get(
            reverse("spc:unit-board", kwargs={"pk": self.unit.pk})
        )
        assert response.status_code == 200
        return response.content.decode()

    def test_rows_per_energy_and_instrument(self):
        html = self._get()
        assert "6MV Chamber Output" in html
        assert "10MV Chamber Output" in html
        assert "Daily kV Dose Output" in html

    def test_typical_and_unusual_verdicts(self):
        html = self._get()
        assert ">typical</span>" in html
        assert ">unusual</span>" in html

    def test_stale_instrument_shows_as_of(self):
        html = self._get()
        assert ">stale</span>" in html
        # the chain spans 20 points from now−32 d, so the last sits at
        # now−13 d
        from django.utils import timezone

        expected = timezone.localtime(timezone_now() - datetime.timedelta(days=13))
        assert expected.strftime("%Y-%m-%d") in html

    def test_common_mode_rendered(self):
        html = self._get()
        assert "Unit common mode" in html
        assert "instruments" in html


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestUnitBoardAgreement(TestCase):
    """The agreement row appears when the unit runs MPC beam checks."""

    @classmethod
    def setUpTestData(cls):
        cls.unit = _unit("Board: H200010")
        cls.array = _series(cls.unit, "Array Chamber Output", energy="6MV")
        _typical_chain(cls.array)
        cls.mpc = _series(cls.unit, "6X Beam Output Change", energy="")
        entries = [(100.0, 100.0)]
        for _ in range(19):
            entries.append((entries[-1][1] + 0.1, entries[-1][1] + 0.1))
        _chain(cls.mpc, entries)
        # put the MPC series in the MPC lane via an MPC-attributed list
        cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
        user, _ = User.objects.get_or_create(
            username="board_tests", defaults={"is_staff": True}
        )
        test = qa_models.Test.objects.create(
            name="MPC 6X Beam Output",
            slug="beamgroup_beamoutputchange_per_6x_board",
            type="simple",
            category=cat,
            created_by=user,
            modified_by=user,
        )
        test_list = qa_utils.create_test_list(name="MPC: Beam Checks Board")
        qa_utils.create_test_list_membership(test_list, test)
        utc = qa_utils.create_unit_test_collection(
            unit=cls.unit, test_collection=test_list
        )
        from qatrack.spc.scope import resolve_series_spec
        from qatrack.spc.services.ingest import ensure_series

        mpc_series, _ = ensure_series(
            cls.unit, test, resolve_series_spec(cls.unit, utc, test)
        )
        # the tracked registry series (list-attributed to the MPC lane)
        cls.mpc_series = mpc_series
        entries2 = [(100.0, 100.0)]
        for _ in range(19):
            entries2.append((entries2[-1][1] + 0.1, entries2[-1][1] + 0.1))
        _chain(mpc_series, entries2)

        cls.user = User.objects.create_user("boardview2", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )

    def setUp(self):
        for key in (
            "spc_lane_series_pks:clinical",
            "spc_lane_series_pks:mpc",
            "spc_unit_board_context:%d:%s" % (self.unit.pk, slugify(self.unit.name)),
        ):
            cache.delete(key)
        self.client.force_login(self.user)

    def tearDown(self):
        for key in (
            "spc_lane_series_pks:clinical",
            "spc_lane_series_pks:mpc",
            "spc_unit_board_context:%d:%s" % (self.unit.pk, slugify(self.unit.name)),
        ):
            cache.delete(key)

    def test_agreement_row_rendered(self):
        response = self.client.get(
            reverse("spc:unit-board", kwargs={"pk": self.unit.pk})
        )
        assert response.status_code == 200
        html = response.content.decode()
        assert "Array vs MPC agreement" in html
        assert "agree" in html
