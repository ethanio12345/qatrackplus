"""Triage recalibration tests (change spc-triage-recalibration).

Covers: the Western Electric/Nelson warn gate (D1), acute/chronic
classification (D2), tolerance-derived forecast levels (D3), and the
centre-out-of-band catalogue flag + candidates (task 1.1).
"""

import datetime
import io
import re

import pytest
from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.scope import resolve_series_spec
from qatrack.spc.services.clinical import (
    STATE_AMBER,
    STATE_GREEN,
    STATE_RED,
    ClinicalStatus,
    classify_acuity,
)
from qatrack.spc.services.forecasting import tolerance_forecast_levels
from qatrack.spc.services.ingest import ensure_series
from qatrack.spc.services.recompute import signal_status


class TestSignalStatus:
    """D1: warn is a Nelson pattern; a bare EWMA breach does not warn."""

    def test_ewma_only_breach_is_ok(self):
        assert signal_status({"ewma_breach": True}) == "ok"

    def test_ewma_plus_nelson_warns(self):
        assert signal_status({"ewma_breach": True, "nelson": [2]}) == "warn"

    def test_nelson_only_warns(self):
        assert signal_status({"nelson": [2, 3]}) == "warn"

    def test_beyond_limits_is_action(self):
        assert signal_status({"beyond_limits": True}) == "action"

    def test_cusum_is_action_even_with_ewma(self):
        assert signal_status({"cusum_breach": True, "ewma_breach": True}) == "action"

    def test_no_outcomes_is_ok(self):
        assert signal_status({}) == "ok"


class TestAcuity:
    """D2: red is always acute; amber is acute when new or trending."""

    def _status(self, state, duration):
        return ClinicalStatus(state=state, duration_sessions=duration)

    def test_red_always_acute(self):
        assert classify_acuity(self._status(STATE_RED, 40)) == "acute"

    def test_green_is_none(self):
        assert classify_acuity(self._status(STATE_GREEN, 2)) is None

    def test_new_amber_is_acute(self):
        assert classify_acuity(self._status(STATE_AMBER, 2)) == "acute"

    def test_held_amber_without_trend_is_chronic(self):
        assert classify_acuity(self._status(STATE_AMBER, 9)) == "chronic"

    def test_held_amber_with_trend_is_acute(self):
        assert (
            classify_acuity(
                self._status(STATE_AMBER, 9),
                forecast_state=models.SpcForecast.STATE_AMBER,
            )
            == "acute"
        )

    def test_held_amber_with_ok_forecast_is_chronic(self):
        assert (
            classify_acuity(
                self._status(STATE_AMBER, 9),
                forecast_state=models.SpcForecast.STATE_OK,
            )
            == "chronic"
        )


@pytest.mark.django_db
class TestToleranceForecastLevels:
    """D3: forecast levels default to the TG-142-derived clinical band."""

    def _setup(self, tol_type="absolute", act=(8, 4, 6, 10), ref=100.0):
        unit = qa_utils.create_unit(name="TL unit")
        test = qa_utils.create_test(name="TL test")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.number}:{test.slug}:raw",
            name=test.name,
            tier="daily",
        )
        tol = qa_utils.create_tolerance(
            tol_type=tol_type,
            act_low=act[0],
            tol_low=act[1],
            tol_high=act[2],
            act_high=act[3],
        )
        reference = qa_utils.create_reference(name=f"TL ref {act}", value=ref)
        qa_utils.create_unit_test_info(unit=unit, test=test, ref=reference, tol=tol)
        return series

    def test_absolute_band_converts_to_reading_units(self):
        series = self._setup(tol_type="absolute")
        early, action = tolerance_forecast_levels(series)
        # reference 100: tol_high 6 -> 106, act_high 10 -> 110
        assert (early, action) == (106.0, 110.0)

    def test_percent_band_converts_at_reference(self):
        series = self._setup(tol_type="percent", act=(-2, -1, 1, 2), ref=100.0)
        early, action = tolerance_forecast_levels(series)
        assert (early, action) == (101.0, 102.0)

    def test_no_test_falls_back(self):
        unit = qa_utils.create_unit(name="TL unit2")
        source = models.SpcSeries.objects.create(
            unit=unit,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.number}:derived-test:raw",
            name="derived",
            tier="daily",
        )
        derived = models.SpcSeries.objects.create(
            unit=unit,
            derived_kind=models.SpcSeries.KIND_DEVIATION,
            source_series=source,
            slug=f"u{unit.number}:src{source.pk}:deviation",
            name="derived dev",
            tier="daily",
        )
        assert tolerance_forecast_levels(derived) is None

    def test_missing_reference_falls_back(self):
        unit = qa_utils.create_unit(name="TL unit3")
        test = qa_utils.create_test(name="TL test3")
        series = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.number}:{test.slug}:raw",
            name=test.name,
            tier="daily",
        )
        tol = qa_utils.create_tolerance(
            tol_type="absolute",
            act_low=-8,
            tol_low=-4,
            tol_high=4,
            act_high=8,
        )
        qa_utils.create_unit_test_info(unit=unit, test=test, tol=tol)
        assert tolerance_forecast_levels(series) is None


@pytest.mark.django_db
class TestCentreOutOfBand:
    """Task 1.1: the catalogue flag and fix_spc_bands candidates."""

    def _machine(self, centre, verdict="ok"):
        """A tracked clinical series with one stable segment at `centre` and
        a stored instance verdict, plus a reference-relative band."""
        unit = qa_utils.create_unit(name="COB unit")
        cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
        user, _ = User.objects.get_or_create(
            username="catalog_tests", defaults={"is_staff": True}
        )
        test = qa_models.Test.objects.create(
            name=f"COB Dose Output {centre} {verdict}",
            slug=f"cob_dose_output_{centre}_{verdict}".replace(".", "_"),
            type="simple",
            category=cat,
            created_by=user,
            modified_by=user,
        )
        test_list = qa_models.TestList.objects.filter(
            name="Daily Constancy Check"
        ).first()
        if test_list is None:
            test_list = qa_utils.create_test_list(name="Daily Constancy Check")
        qa_utils.create_test_list_membership(test_list, test)
        utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
        series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))

        reference = qa_utils.create_reference(name=f"COB ref {centre}", value=100.0)
        tol = qa_utils.create_tolerance(
            tol_type="absolute",
            act_low=-1,
            tol_low=-0.5,
            tol_high=0.5,
            act_high=1,
        )
        uti = qa_models.UnitTestInfo.objects.filter(unit=unit, test=test).first()
        if uti is None:
            uti = qa_utils.create_unit_test_info(
                unit=unit, test=test, ref=reference, tol=tol
            )
        else:
            uti.reference = reference
            uti.tolerance = tol
            uti.save()
        tli = qa_utils.create_test_list_instance(
            unit_test_collection=utc, work_completed=timezone.now()
        )
        ti = qa_utils.create_test_instance(
            tli,
            unit_test_info=uti,
            value=centre,
            work_completed=timezone.now(),
            status=qa_utils.create_status(),
        )
        ti.pass_fail = verdict
        ti.save(calculate_pass_fail=False)

        start = timezone.now() - datetime.timedelta(days=60)
        t = start
        for i in range(30):
            t = t + datetime.timedelta(days=1)
            # the last point carries the instance so the stored verdicts
            # resolve through SpcPoint.test_instance (the ingest linkage)
            models.SpcPoint.objects.create(
                series=series,
                work_completed=t,
                value_raw=centre,
                value_clean=centre,
                test_instance=ti if i == 29 else None,
            )
        from qatrack.spc.services.recompute import recompute_series

        recompute_series(series)
        return series

    def test_passing_verdicts_out_of_band_is_flagged(self):
        # centre 101.5 vs reference 100 with a +/-1 band: diff 1.5 > 1
        series = self._machine(centre=101.5, verdict="ok")
        from qatrack.spc.services.catalog import catalog_rows

        rows = catalog_rows()
        row = [r for r in rows if r["test_slug"] == series.test.slug][0]
        assert row["flags"]["centre_out_of_band"] is True

    def test_failing_verdicts_are_not_candidates(self):
        # same geometry but myQA says action: a genuine violation, not a
        # reference mismatch
        series = self._machine(centre=101.5, verdict="action")
        from qatrack.spc.services.catalog import catalog_rows, offset_band_candidates

        rows = catalog_rows()
        row = [r for r in rows if r["test_slug"] == series.test.slug][0]
        assert row["flags"]["centre_out_of_band"] is False
        assert all(
            r["test_slug"] != series.test.slug
            for r, _s, _c, _p in offset_band_candidates()
        )

    def test_candidate_proposal_recentres_reference(self):
        series = self._machine(centre=101.5, verdict="ok")
        from qatrack.spc.services.catalog import offset_band_candidates

        candidates = offset_band_candidates()
        match = [c for c in candidates if c[1].pk == series.pk]
        assert len(match) == 1
        row, _s, centre, proposal = match[0]
        assert proposal["kind"] == "reference"
        # band kept (width 2), re-centred on the reading: new ref = 101.5
        assert proposal["suggested_reference"] == pytest.approx(101.5)
        assert row["centre"] == pytest.approx(101.5)


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestStatusStrip(TestCase):
    """4.1: the homepage beam-status strip (Level-1 glance)."""

    @classmethod
    def setUpTestData(cls):

        cls.user = User.objects.create_user("stripview", "x@y.z", "pw")
        cls.plain = User.objects.create_user("stripplain", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )

    def setUp(self):
        from django.core.cache import cache

        for key in ("spc_status_strip", "spc_dashboard_context", "spc_status_wall"):
            cache.delete(key)
        cache.delete("qatrack_home_trees:%d:" % self.user.pk)
        cache.delete("qatrack_home_trees:%d:" % self.plain.pk)
        self.client.force_login(self.user)

    def tearDown(self):
        from django.core.cache import cache

        for key in ("spc_status_strip", "spc_dashboard_context", "spc_status_wall"):
            cache.delete(key)

    def _quiet_machine(self):
        unit = qa_utils.create_unit(name="STRIP quiet unit")
        cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
        user, _ = User.objects.get_or_create(
            username="catalog_tests", defaults={"is_staff": True}
        )
        test = qa_models.Test.objects.create(
            name="STRIP 6MV Dose Output",
            slug="strip_dose_output_quiet",
            type="simple",
            category=cat,
            created_by=user,
            modified_by=user,
        )
        test_list = qa_utils.create_test_list(name="Daily Constancy Check S")
        qa_utils.create_test_list_membership(test_list, test)
        utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
        series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
        start = timezone.now() - datetime.timedelta(days=10)
        t = start
        for _ in range(12):
            t = t + datetime.timedelta(days=1)
            models.SpcPoint.objects.create(
                series=series, work_completed=t, value_raw=100.0, value_clean=100.0
            )
        return series

    def test_quiet_fleet_reads_all_quiet(self):
        from qatrack.spc.views import status_strip_context

        self._quiet_machine()
        ctx = status_strip_context()
        assert ctx["flagged"] == []
        assert ctx["n_machines"] == 1

    def test_homepage_renders_strip(self):
        self._quiet_machine()
        response = self.client.get("/")
        assert response.status_code == 200
        html = response.content.decode()
        assert "Beam status" in html
        assert "All quiet" in html

    def test_homepage_without_permission_has_no_strip(self):
        self.client.force_login(self.plain)
        response = self.client.get("/")
        assert response.status_code == 200
        assert "Beam status" not in response.content.decode()


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestSurfaces(TestCase):
    """4.2/4.3: wall page + governance page + review coverage fix."""

    @classmethod
    def setUpTestData(cls):
        from django.contrib.auth.models import Group

        cls.user = User.objects.create_user("surfview", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )
        cls.user.groups.add(Group.objects.get_or_create(name="Physicist")[0])

    def setUp(self):
        from django.core.cache import cache

        for key in (
            "spc_status_strip",
            "spc_dashboard_context",
            "spc_status_wall",
            "spc_governance",
            "spc_review_context:all",
            "spc_lane_series_pks:clinical",
            "spc_lane_series_pks:mpc",
        ):
            cache.delete(key)
        self.client.force_login(self.user)

    def tearDown(self):
        from django.core.cache import cache

        for key in (
            "spc_status_wall",
            "spc_governance",
            "spc_review_context:all",
        ):
            cache.delete(key)

    def test_wall_page_renders_dark_rows(self):
        unit = qa_utils.create_unit(name="WALL unit")
        cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
        user, _ = User.objects.get_or_create(
            username="catalog_tests", defaults={"is_staff": True}
        )
        test = qa_models.Test.objects.create(
            name="WALL 6MV Dose Output",
            slug="wall_dose_output",
            type="simple",
            category=cat,
            created_by=user,
            modified_by=user,
        )
        test_list = qa_utils.create_test_list(name="Daily Constancy Check W")
        qa_utils.create_test_list_membership(test_list, test)
        utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
        series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
        start = timezone.now() - datetime.timedelta(days=10)
        t = start
        for i in range(12):
            t = t + datetime.timedelta(days=1)
            models.SpcPoint.objects.create(
                series=series,
                work_completed=t,
                value_raw=100.0 + i * 0.01,
                value_clean=100.0 + i * 0.01,
            )
        response = self.client.get(reverse("spc:status-wall"))
        assert response.status_code == 200
        html = response.content.decode()
        assert "WALL unit" in html
        assert "<polyline" in html  # the sparkline
        assert "refresh" in html.lower()  # auto-refresh meta

    def test_governance_renders_aggregates(self):
        response = self.client.get(reverse("spc:governance"))
        assert response.status_code == 200
        html = response.content.decode()
        assert "Band-problem queue" in html
        assert "QC sessions (30 d)" in html

    def test_review_coverage_number_renders(self):
        response = self.client.get(reverse("spc:review"))
        assert response.status_code == 200
        html = response.content.decode()
        assert re.search(
            r"\(\d+ series tracked\)", html
        ), "coverage series count must render as a number"
        assert "{{ coverage.series }}" not in html


@pytest.mark.django_db
class TestFixSpcBandsCommand(TestCentreOutOfBand):
    """Task 1.2: dry-run writes nothing; --apply writes the reference once."""

    def _run(self, *args):
        from django.core.management import call_command

        out = io.StringIO()
        call_command("fix_spc_bands", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_writes_nothing(self):
        series = self._machine(centre=101.5, verdict="ok")
        output = self._run()
        assert "DRY-RUN" in output
        assert str(series.unit.name) in output
        ref = qa_models.UnitTestInfo.objects.get(
            unit=series.unit, test=series.test
        ).reference
        ref.refresh_from_db()
        assert ref.value == 100.0  # untouched

    def test_apply_writes_reference_and_is_idempotent(self):
        series = self._machine(centre=101.5, verdict="ok")
        output = self._run("--apply")
        assert "WRITTEN" in output
        ref = qa_models.UnitTestInfo.objects.get(
            unit=series.unit, test=series.test
        ).reference
        ref.refresh_from_db()
        assert ref.value == pytest.approx(101.5)
        # the corrected reference puts the centre inside the band
        assert abs(ref.value - 101.5) <= 1.0
        # second run: the flag no longer fires (centre now in band)
        output2 = self._run()
        assert str(series.unit.name) not in output2


@pytest.mark.django_db
class TestPercentBandProposals:
    """Percent-band candidates (2026-12-11 physics review): a stable series
    gets a reference proposal, a series whose live data scatters wider than
    the band stays review-only (process problem, not a stale reference),
    and a zero-width band can never be fixed by moving the reference."""

    def _machine(self, values, act=(-2.0, -1.5, 1.5, 2.0), ref_value=100.0):
        """A tracked clinical series with a percent band and a stable
        segment built from `values` (chronological)."""
        unit = qa_utils.create_unit(name="PCT unit")
        cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
        user, _ = User.objects.get_or_create(
            username="pct_tests", defaults={"is_staff": True}
        )
        test = qa_models.Test.objects.create(
            name=f"PCT Dose Output {values[0]} {act[0]}",
            slug=f"pct_dose_output_{act[0]}_{values[0]}".replace(".", "_").replace(
                "-", "m"
            ),
            type="simple",
            category=cat,
            created_by=user,
            modified_by=user,
        )
        test_list = qa_models.TestList.objects.filter(
            name="Daily Constancy Check"
        ).first()
        if test_list is None:
            test_list = qa_utils.create_test_list(name="Daily Constancy Check")
        qa_utils.create_test_list_membership(test_list, test)
        utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
        series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))

        reference = qa_utils.create_reference(
            name=f"PCT ref {values[0]}", value=ref_value
        )
        tol = qa_utils.create_tolerance(
            tol_type="percent",
            act_low=act[0],
            tol_low=act[1],
            tol_high=act[2],
            act_high=act[3],
        )
        uti = qa_models.UnitTestInfo.objects.filter(unit=unit, test=test).first()
        if uti is None:
            uti = qa_utils.create_unit_test_info(
                unit=unit, test=test, ref=reference, tol=tol
            )
        else:
            uti.reference = reference
            uti.tolerance = tol
            uti.save()
        tli = qa_utils.create_test_list_instance(
            unit_test_collection=utc, work_completed=timezone.now()
        )
        ti = qa_utils.create_test_instance(
            tli,
            unit_test_info=uti,
            value=values[-1],
            work_completed=timezone.now(),
            status=qa_utils.create_status(),
        )
        ti.pass_fail = "ok"
        ti.save(calculate_pass_fail=False)

        start = timezone.now() - datetime.timedelta(days=60)
        t = start
        for i, val in enumerate(values):
            t = t + datetime.timedelta(days=1)
            models.SpcPoint.objects.create(
                series=series,
                work_completed=t,
                value_raw=val,
                value_clean=val,
                test_instance=ti if i == len(values) - 1 else None,
            )
        from qatrack.spc.services.recompute import recompute_series

        recompute_series(series)
        return series

    def _proposal_for(self, series):
        from qatrack.spc.services.catalog import offset_band_candidates

        match = [c for c in offset_band_candidates() if c[1].pk == series.pk]
        assert len(match) == 1, "series must be a candidate"
        return match[0][3]

    def test_stable_percent_series_gets_reference_proposal(self):
        series = self._machine([102.4, 102.6] * 15)
        proposal = self._proposal_for(series)
        assert proposal["kind"] == "reference"
        assert 102.0 < proposal["suggested_reference"] < 103.0
        assert "scatter" in proposal["note"]

    def test_scattered_percent_series_stays_review_only(self):
        # swings ±3 around ~105: centre beyond the band, scatter wider too
        series = self._machine([102.0, 108.0] * 15)
        proposal = self._proposal_for(series)
        assert proposal["kind"] == "review-only"
        assert "physicist review" in proposal["note"]

    def test_zero_width_band_stays_review_only(self):
        series = self._machine([103.0] * 30, act=(0.0, 0.0, 0.0, 0.0))
        proposal = self._proposal_for(series)
        assert proposal["kind"] == "review-only"
        assert "zero-width" in proposal["note"]

    def test_thin_history_stays_review_only(self):
        from qatrack.spc.services.catalog import (
            _percent_band_proposal,
            _recent_clean_values,
        )

        series = self._machine([102.5] * 30)
        pts = list(
            models.SpcPoint.objects.filter(series=series).order_by("-work_completed")
        )
        for p in pts[4:]:
            p.delete()
        assert len(_recent_clean_values(series)) == 4
        tol = qa_models.UnitTestInfo.objects.get(
            unit=series.unit, test=series.test
        ).tolerance
        proposal = _percent_band_proposal(
            tol, series, centre=102.5, ref=100.0, row={"band": (-2.0, -1.5, 1.5, 2.0)}
        )
        assert proposal["kind"] == "review-only"
        assert "fewer than 5" in proposal["note"]


@pytest.mark.django_db
class TestHiddenUnitsExcluded:
    """Decommissioned/retired machines stay out of the SPC surfaces
    (user directive 2026-12-11: CST15 not needed; LA414/LA512 already)."""

    def _unit_series(self, unit_name):
        unit = qa_utils.create_unit(name=unit_name)
        cat, _ = qa_models.Category.objects.get_or_create(
            name="SPC tests", defaults={"slug": "spc_tests"}
        )
        user, _ = User.objects.get_or_create(
            username="catalog_tests", defaults={"is_staff": True}
        )
        test = qa_models.Test.objects.create(
            name=f"6MV Dose Output {unit_name}",
            slug=f"do_{unit_name.split(':')[0].lower()}",
            type="simple",
            category=cat,
            created_by=user,
            modified_by=user,
        )
        test_list = qa_utils.create_test_list(name=f"Daily Constancy Check {unit_name}")
        qa_utils.create_test_list_membership(test_list, test)
        utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
        series, _ = ensure_series(unit, test, resolve_series_spec(unit, utc, test))
        return series

    def test_decommissioned_units_absent_from_catalogue_and_band_tools(self):
        from qatrack.spc.scope import load_dashboard_config
        from qatrack.spc.services.catalog import catalog_rows, offset_band_candidates

        hidden_prefixes = tuple(load_dashboard_config().hidden)
        assert hidden_prefixes  # config carries the retirement list
        # a series on a unit named like a decommissioned machine must be
        # excluded from the catalogue and the band-problem tools
        series = self._unit_series("LA414: H191733")
        slugs = {r["test_slug"] for r in catalog_rows()}
        assert series.test.slug not in slugs
        assert all(c[1].pk != series.pk for c in offset_band_candidates())

    def test_active_unit_still_present(self):
        from qatrack.spc.services.catalog import catalog_rows

        series = self._unit_series("ACTIVE: H200000")

        rows = catalog_rows()
        slugs = {r["test_slug"] for r in rows}
        assert series.test.slug in slugs
