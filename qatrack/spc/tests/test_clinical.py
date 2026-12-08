"""Clinical status derivation tests (change spc-clinical-boards, task 2.3).

Covers each rule of services/clinical.py: verdict-based monthly states, the
statistical two-consecutive-session daily rule, the zero-width /
not-applicable guards, warning-range duration in consecutive sessions,
cadence-aware staleness, the trailing-90-day flag count (old flags demoted)
and the as-of date.
"""

import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.scope import resolve_series_spec
from qatrack.spc.services.clinical import (
    SOURCE_MYQA,
    SOURCE_STATISTICAL,
    STATE_AMBER,
    STATE_GREEN,
    STATE_NO_DATA,
    STATE_NOT_APPLICABLE,
    STATE_RED,
    clinical_statuses,
)
from qatrack.spc.services.ingest import ensure_series


def _make_series(
    list_name="MPC: Beam Checks L1",
    slug="beamgroup_beamoutputchange_per_l1",
    test_name="L1 Beam Output Change",
    tier="daily",
):
    unit = qa_utils.create_unit()
    cat, _ = qa_models.Category.objects.get_or_create(name="SPC tests")
    user, _ = User.objects.get_or_create(
        username="clinical_tests", defaults={"is_staff": True}
    )
    test = qa_models.Test.objects.create(
        name=test_name,
        slug=slug,
        type="simple",
        category=cat,
        created_by=user,
        modified_by=user,
    )
    test_list = qa_utils.create_test_list(name=list_name)
    qa_utils.create_test_list_membership(test_list, test)
    utc = qa_utils.create_unit_test_collection(unit=unit, test_collection=test_list)
    spec = resolve_series_spec(unit, utc, test)
    series, _ = ensure_series(unit, test, spec)
    if tier != (series.tier or "daily"):
        series.tier = tier
        series.save(update_fields=["tier", "modified"])
    return unit, test, series, utc


def _point(series, ti, when, value=1.0):
    return models.SpcPoint.objects.create(
        series=series,
        test_instance=ti,
        work_completed=when,
        value_raw=value,
        value_clean=value,
    )


def _signal(point, rules, when, status="warn"):
    outcomes = {rule: True for rule in rules}
    if "beyond_limits" in outcomes or "cusum_breach" in outcomes:
        status = "action"
    return models.SpcSignal.objects.create(
        series=point.series,
        point=point,
        work_completed=when,
        rule_outcomes=outcomes,
        status=status,
    )


def _instance(utc, test, when, pass_fail="ok", value=1.0, skipped=False):
    from qatrack.qa.tests import utils as qa_utils

    uti, _ = qa_models.UnitTestInfo.objects.get_or_create(unit=utc.unit, test=test)
    tli = qa_utils.create_test_list_instance(
        unit_test_collection=utc, work_completed=when
    )
    ti = qa_utils.create_test_instance(
        tli,
        unit_test_info=uti,
        value=value,
        work_completed=when,
        status=qa_utils.create_status(),
    )
    ti.pass_fail = pass_fail
    ti.skipped = skipped
    ti.save(calculate_pass_fail=False)
    return ti


def _fixed_now(days_ahead=0):
    return timezone.now() + datetime.timedelta(days=days_ahead)


class TestMonthlyVerdictStates(TestCase):
    """Verdict-based states for monthly-tier series (red/amber/green)."""

    def setUp(self):
        self.unit, self.test, self.series, self.utc = _make_series(
            list_name="2.Phys.Chamber.L1",
            slug="chamber_l1_output",
            test_name="L1 Chamber Output",
            tier="monthly",
        )

    def test_red_from_action_verdict(self):
        ti = _instance(self.utc, self.test, timezone.now(), pass_fail="action")
        _point(self.series, ti, timezone.now())
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_RED
        assert status.source == SOURCE_MYQA
        assert status.verdict == "action"
        assert status.duration_sessions == 1
        assert status.flags_90d == 1
        assert status.as_of is not None

    def test_amber_from_tolerance_verdict(self):
        ti = _instance(self.utc, self.test, timezone.now(), pass_fail="tolerance")
        _point(self.series, ti, timezone.now())
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_AMBER and status.verdict == "tolerance"

    def test_green_from_ok_verdict(self):
        ti = _instance(self.utc, self.test, timezone.now(), pass_fail="ok")
        _point(self.series, ti, timezone.now())
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_GREEN

    def test_old_flag_demoted_to_count(self):
        """A flag 145 days ago leaves the state green; only history counts
        and even that falls out of the trailing-90-day window."""
        old = timezone.now() - datetime.timedelta(days=145)
        ti_old = _instance(self.utc, self.test, old, pass_fail="action")
        _point(self.series, ti_old, old)
        ti_now = _instance(self.utc, self.test, timezone.now(), pass_fail="ok")
        _point(self.series, ti_now, timezone.now())
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_GREEN  # latest verdict rules the colour
        assert status.flags_90d == 0  # 145-day-old flag is out of the window
        assert status.duration_sessions == 0

    def test_duration_counts_consecutive_amber_sessions(self):
        base = timezone.now()
        for days_ago in (21, 14, 7, 0):
            when = base - datetime.timedelta(days=days_ago)
            pf = "tolerance" if days_ago in (14, 7, 0) else "ok"
            ti = _instance(self.utc, self.test, when, pass_fail=pf)
            _point(self.series, ti, when)
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_AMBER
        assert status.duration_sessions == 3

    def test_not_applicable_verdict(self):
        ti = _instance(self.utc, self.test, timezone.now(), pass_fail="no_tol")
        _point(self.series, ti, timezone.now())
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_NOT_APPLICABLE

    def test_not_applicable_skipped_instance(self):
        ti = _instance(
            self.utc, self.test, timezone.now(), pass_fail="action", skipped=True
        )
        _point(self.series, ti, timezone.now())
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_NOT_APPLICABLE

    def test_no_points_is_no_data(self):
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_NO_DATA
        assert status.stale is True


class TestDailyStatisticalRule(TestCase):
    """limits_cusum_x2: two consecutive breaching sessions -> amber."""

    def setUp(self):
        self.unit, self.test, self.series, self.utc = _make_series()

    def test_two_consecutive_breaches_amber(self):
        base = timezone.now()
        for days_ago, rules in ((10, ["beyond_limits"]), (0, ["cusum_breach"])):
            when = base - datetime.timedelta(days=days_ago)
            ti = _instance(self.utc, self.test, when, pass_fail="ok")
            point = _point(self.series, ti, when)
            _signal(point, rules, when)
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_AMBER
        assert status.source == SOURCE_STATISTICAL
        assert status.duration_sessions == 2

    def test_single_session_breach_stays_green(self):
        base = timezone.now()
        for days_ago, rules in ((10, []), (0, ["beyond_limits"])):
            when = base - datetime.timedelta(days=days_ago)
            ti = _instance(self.utc, self.test, when, pass_fail="ok")
            point = _point(self.series, ti, when)
            if rules:
                _signal(point, rules, when)
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_GREEN  # trend alone never colours amber

    def test_daily_duration_counts_sessions_with_a_week_gap(self):
        """Sessions at the series' own cadence: two amber sessions a week
        apart count as 2, not 7 days."""
        base = timezone.now()
        for days_ago in (7, 0):
            when = base - datetime.timedelta(days=days_ago)
            ti = _instance(self.utc, self.test, when, pass_fail="ok")
            point = _point(self.series, ti, when)
            _signal(point, ["beyond_limits"], when)
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.state == STATE_AMBER
        assert status.duration_sessions == 2

    def test_flags_90d_counts_breach_sessions(self):
        base = timezone.now()
        for days_ago, breach in ((40, True), (20, True), (5, False)):
            when = base - datetime.timedelta(days=days_ago)
            ti = _instance(self.utc, self.test, when, pass_fail="ok")
            point = _point(self.series, ti, when)
            if breach:
                _signal(point, ["beyond_limits"], when)
        status = clinical_statuses([self.series])[self.series.pk]
        assert status.flags_90d == 2


class TestGuardsAndStaleness(TestCase):
    """Zero-width guard, staleness windows, as-of dates."""

    def test_zero_width_band_shows_not_applicable(self):
        unit, test, series, utc = _make_series(
            list_name="MPC: Beam Checks L2",
            slug="beamgroup_beamoutputchange_per_l2",
            test_name="L2 Beam Output Change",
        )
        ti = _instance(utc, test, timezone.now(), pass_fail="action")
        _point(series, ti, timezone.now())
        # degenerate band on the (unit, test) UTI
        user, _ = qa_models.User.objects.get_or_create(
            username="clinical_tests", defaults={"is_staff": True}
        )
        tol = qa_models.Tolerance.objects.create(
            type="absolute",
            act_low=0,
            tol_low=0,
            tol_high=0,
            act_high=0,
            created_by=user,
            modified_by=user,
        )
        uti = qa_models.UnitTestInfo.objects.get(unit=unit, test=test)
        uti.tolerance = tol
        uti.save()
        status = clinical_statuses([series])[series.pk]
        assert status.state == STATE_NOT_APPLICABLE
        assert "zero-width" in " ".join(status.reasons)

    def test_stale_daily_instrument_shows_as_of(self):
        """A daily instrument 12 days since its last reading is stale (>7 d)
        but still shows its last-known state with the as-of date."""
        unit, test, series, utc = _make_series(
            list_name="MPC: Beam Checks L3",
            slug="beamgroup_beamoutputchange_per_l3",
            test_name="L3 Beam Output Change",
        )
        old = timezone.now() - datetime.timedelta(days=12)
        ti = _instance(utc, test, old, pass_fail="ok")
        _point(series, ti, old)
        status = clinical_statuses([series], now=timezone.now())[series.pk]
        assert status.stale is True  # 12 d > 7 d daily cadence
        assert status.state == STATE_GREEN  # statistical: no breaches recorded
        assert status.source == SOURCE_STATISTICAL
        assert status.as_of is not None

    def test_fresh_monthly_series_not_stale(self):
        unit, test, series, utc = _make_series(
            list_name="2.Phys.Chamber.L3",
            slug="chamber_l3_output",
            test_name="L3 Chamber Output",
            tier="monthly",
        )
        ti = _instance(utc, test, timezone.now(), pass_fail="ok")
        _point(series, ti, timezone.now())
        status = clinical_statuses([series])[series.pk]
        assert status.stale is False

    def test_stale_monthly_series_shows_last_known_red(self):
        """60 days without a monthly reading (>45 d cadence): stale, and the
        last-known action verdict still reads red with its as-of date."""
        unit, test, series, utc = _make_series(
            list_name="2.Phys.Chamber.L4",
            slug="chamber_l4_output",
            test_name="L4 Chamber Output",
            tier="monthly",
        )
        old = timezone.now() - datetime.timedelta(days=60)
        ti = _instance(utc, test, old, pass_fail="action")
        _point(series, ti, old)
        status = clinical_statuses([series])[series.pk]
        assert status.stale is True  # 60 d > 45 d monthly cadence
        assert status.state == STATE_RED
        assert status.source == SOURCE_MYQA
        assert status.as_of is not None
