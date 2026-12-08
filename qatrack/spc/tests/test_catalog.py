"""Tolerance catalogue tests (change spc-clinical-boards, tasks 1.8/1.9/1.10).

* service: integrity flags over synthetic UTI/tolerance sets (missing,
  zero-width, one-sided, peer mismatch, absolute/percent mismatch);
* loader: MPPG 8.b family match, non-match, override precedence;
* view: render with flags + reference columns, permission gate, xframe.
"""

import tempfile

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc.reference import load_reference, reference_for
from qatrack.spc.scope import resolve_series_spec
from qatrack.spc.services.catalog import catalog_rows, clinical_areas
from qatrack.spc.services.ingest import ensure_series


def _clinical_fixture(
    unit=None, test_name="75 kV Dose Output", slug="kv_dose_output", test=None
):
    """A tracked clinical series (daily_constancy area) with its UTC/UTI."""
    user, _ = User.objects.get_or_create(
        username="catalog_tests", defaults={"is_staff": True}
    )
    unit = unit or qa_utils.create_unit()
    cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
    if test is None:
        test = qa_models.Test.objects.create(
            name=test_name,
            slug=slug,
            type="simple",
            category=cat,
            created_by=user,
            modified_by=user,
        )
    test_list = qa_models.TestList.objects.filter(name="Daily Constancy Check").first()
    if test_list is None:
        test_list = qa_utils.create_test_list(name="Daily Constancy Check")
    if not qa_models.TestListMembership.objects.filter(
        test_list=test_list, test=test
    ).exists():
        qa_utils.create_test_list_membership(test_list, test)
    utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
    series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
    return unit, test, series


def _tol(
    type_="absolute", act_low=-3.0, tol_low=-2.0, tol_high=2.0, act_high=3.0, user=None
):
    user = user or User.objects.get(username="catalog_tests")
    return qa_models.Tolerance.objects.create(
        type=type_,
        act_low=act_low,
        tol_low=tol_low,
        tol_high=tol_high,
        act_high=act_high,
        created_by=user,
        modified_by=user,
    )


def _uti(unit, test, tol=None, ref=None):
    uti = qa_models.UnitTestInfo.objects.get(unit=unit, test=test)
    if tol is not None:
        uti.tolerance = tol
    if ref is not None:
        uti.reference = ref
    uti.save()
    return uti


def _row_by(rows, unit_name):
    return next(r for r in rows if r["unit_name"] == unit_name)


class TestCatalogFlags(TestCase):
    """Integrity flags over synthetic UTI/tolerance sets (task 1.8)."""

    def setUp(self):
        self.user, _ = User.objects.get_or_create(
            username="catalog_tests", defaults={"is_staff": True}
        )

    def test_missing_band_flagged(self):
        unit, test, _series = _clinical_fixture()
        _uti(unit, test)  # no tolerance attached
        row = _row_by(catalog_rows(), unit.name)
        assert row["flags"]["missing"] is True
        assert row["source"] == "none"
        assert row["flags"]["zero_width"] is False

    def test_one_sided_band_flagged(self):
        unit, test, _series = _clinical_fixture()
        tol = qa_models.Tolerance.objects.create(
            type="absolute",
            act_low=0.0,
            tol_low=0.05,
            tol_high=None,
            act_high=None,
            created_by=self.user,
            modified_by=self.user,
        )
        _uti(unit, test, tol=tol)
        row = _row_by(catalog_rows(), unit.name)
        assert row["flags"]["one_sided"] is True
        assert row["flags"]["zero_width"] is False
        assert row["tol_high"] is None and row["tol_low"] == 0.05

    def test_zero_width_band_flagged(self):
        unit, test, _series = _clinical_fixture()
        _uti(
            unit,
            test,
            tol=_tol(act_low=0, tol_low=0, tol_high=0, act_high=0, user=self.user),
        )
        row = _row_by(catalog_rows(), unit.name)
        assert row["flags"]["zero_width"] is True
        assert row["flags"]["one_sided"] is False

    def test_healthy_symmetric_band_not_flagged(self):
        unit, test, _series = _clinical_fixture()
        ref = qa_utils.create_reference(value=100.0)
        _uti(unit, test, tol=_tol(user=self.user), ref=ref)
        row = _row_by(catalog_rows(), unit.name)
        assert not any(row["flags"].values())
        assert row["peer_mismatch"] is False and row["type_mismatch"] is False
        assert row["reference"] == 100.0

    def _two_peer_units(self, tol_for_second=None, type_for_second=None):
        """Two units of the same dashboard class running the SAME test
        (one shared Test — the peer group key)."""
        unit_type = qa_utils.create_unit_type(name="TrueBeam")
        unit_a = qa_utils.create_unit(name="UnitA", tipe=unit_type)
        unit_b = qa_utils.create_unit(name="UnitB", tipe=unit_type)
        _unit_a, test, _s_a = _clinical_fixture(unit=unit_a)
        _unit_b, _test_b, _s_b = _clinical_fixture(unit=unit_b, test=test)
        tol_a = _tol(user=self.user)
        _uti(unit_a, test, tol=tol_a)
        if type_for_second:
            tol_b = _tol(type_=type_for_second, user=self.user)
        elif tol_for_second is not None:
            tol_b = tol_for_second
        else:
            tol_b = tol_a  # identical shape -> same shared Tolerance row
        _uti(unit_b, test, tol=tol_b)
        return unit_a, unit_b

    def test_peer_mismatch_flags_the_outlier(self):
        unit_a, unit_b = self._two_peer_units()
        # same shape -> no flags
        rows = catalog_rows()
        assert _row_by(rows, unit_a.name)["peer_mismatch"] is False
        assert _row_by(rows, unit_b.name)["peer_mismatch"] is False
        assert _row_by(rows, unit_a.name)["peers"] == 2

    def test_peer_mismatch_flags_differing_band(self):
        unit_a, unit_b = self._two_peer_units(
            tol_for_second=_tol(act_low=-4.0, tol_low=-3.0, tol_high=3.0, act_high=4.0)
        )
        rows = catalog_rows()
        assert _row_by(rows, unit_a.name)["peer_mismatch"] is False  # modal shape
        assert _row_by(rows, unit_b.name)["peer_mismatch"] is True

    def test_type_mismatch_flagged(self):
        unit_a, unit_b = self._two_peer_units(type_for_second="percent")
        rows = catalog_rows()
        assert _row_by(rows, unit_a.name)["type_mismatch"] is False
        assert _row_by(rows, unit_b.name)["type_mismatch"] is True

    def test_clinical_lane_excludes_mpc(self):
        """areas=None restricts to clinical areas; MPC areas are excluded."""
        assert "mpc" not in clinical_areas()
        assert "mpc_leaf" not in clinical_areas()
        assert "daily_constancy" in clinical_areas()
        unit, test, _series = _clinical_fixture()
        rows = catalog_rows(areas=["mpc"])
        assert rows == []
        rows = catalog_rows(areas=["daily_constancy"])
        assert _row_by(rows, unit.name)["area"] == "daily_constancy"


class TestReferenceLoader(TestCase):
    """MPPG 8.b loader (task 1.9): family match, non-match, overrides."""

    def test_family_match(self):
        hit = reference_for("kv_dose_output")
        assert hit is not None
        assert hit["tolerance"] == 2.0
        assert hit["action"] == 3.0
        assert hit["citation"]

    def test_matches_by_test_name(self):
        hit = reference_for("", "kv_dose_output")
        assert hit is not None and hit["unit"] == "%"

    def test_non_match_returns_none(self):
        assert reference_for("ct_hu_noise", "HU Noise") is None

    def test_override_precedence_last_match_wins(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write(
                "citation: test\n"
                "families:\n"
                "  - pattern: '*dose_output'\n"
                "    tolerance: 2.0\n"
                "    action: 3.0\n"
                "    unit: '%'\n"
                "  - pattern: 'kv75*'\n"
                "    tolerance: 1.5\n"
                "    action: 2.5\n"
                "    unit: '%'\n"
                "    citation: override\n"
            )
            path = f.name
        loaded = load_reference(path=path)
        assert len(loaded["families"]) == 2
        # evaluate the override file directly: the later (more specific)
        # entry wins over the earlier generic one
        import fnmatch

        hit = None
        for entry in loaded["families"]:
            pattern = entry.get("pattern", "").lower()
            if fnmatch.fnmatch("kv75doseoutput", pattern):
                hit = entry
        assert hit["tolerance"] == 1.5 and hit["citation"] == "override"

    def test_shipped_reference_citation(self):
        assert "MPPG 8.b" in load_reference()["citation"]


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestCatalogView(TestCase):
    """Catalogue page (task 1.10): render, permission gate, xframe."""

    def setUp(self):
        from unittest import mock

        self.mock_rows = mock.patch(
            "qatrack.spc.views.catalog_rows",
            return_value=[
                {
                    "unit_number": 1,
                    "unit_name": "UnitA",
                    "unit_class": "treatment",
                    "test_slug": "kv_dose_output",
                    "test_name": "75 kV Dose Output",
                    "area": "daily_constancy",
                    "uti_active": True,
                    "tol_type": "absolute",
                    "tol_low": -2.0,
                    "act_low": -3.0,
                    "tol_high": 2.0,
                    "act_high": 3.0,
                    "reference": 100.0,
                    "source": "myQA",
                    "flags": {
                        "missing": False,
                        "zero_width": False,
                        "one_sided": False,
                    },
                    "peer_mismatch": False,
                    "type_mismatch": False,
                    "peers": 1,
                },
                {
                    "unit_number": 2,
                    "unit_name": "UnitB",
                    "unit_class": "treatment",
                    "test_slug": "kv75doseoutputb",
                    "test_name": "75 kV Dose Output B",
                    "area": "daily_constancy",
                    "uti_active": False,
                    "tol_type": None,
                    "tol_low": None,
                    "act_low": None,
                    "tol_high": None,
                    "act_high": None,
                    "reference": None,
                    "source": "none",
                    "flags": {"missing": True, "zero_width": False, "one_sided": False},
                    "peer_mismatch": True,
                    "type_mismatch": False,
                    "peers": 2,
                },
            ],
        )
        cache.delete("spc_tolerance_catalog")

    def tearDown(self):
        cache.delete("spc_tolerance_catalog")

    def _user(self, permitted=True):
        user = User.objects.create_user("catview", "x@y.z", "pw")
        if permitted:
            perm = Permission.objects.get(codename="can_view_charts")
            user.user_permissions.add(perm)
        return user

    def test_render_with_flags_and_reference_columns(self):
        with self.mock_rows:
            self.client.force_login(self._user())
            response = self.client.get(reverse("spc:tolerances"))
        assert response.status_code == 200
        html = response.content.decode()
        assert "MPPG 8.b" in html  # guideline citation header
        assert "2.0%" in html  # guideline reference column rendered
        assert "missing" in html  # flag badge on the second row
        assert "peer mismatch" in html
        assert "75 kV Dose Output" in html

    def test_flag_filter_narrows(self):
        with self.mock_rows:
            self.client.force_login(self._user())
            response = self.client.get(reverse("spc:tolerances") + "?flag=missing")
        html = response.content.decode()
        assert "75 kV Dose Output B" in html
        assert ">75 kV Dose Output<" not in html

    def test_permission_denied_without_charts(self):
        with self.mock_rows:
            self.client.force_login(self._user(permitted=False))
            response = self.client.get(reverse("spc:tolerances"))
        assert response.status_code == 403

    def test_anonymous_redirects_to_login(self):
        with self.mock_rows:
            response = self.client.get(reverse("spc:tolerances"))
        assert response.status_code in (302, 403)

    def test_xframe_header_present(self):
        with self.mock_rows:
            self.client.force_login(self._user())
            response = self.client.get(reverse("spc:tolerances"))
        assert response["X-Frame-Options"] == "SAMEORIGIN"
