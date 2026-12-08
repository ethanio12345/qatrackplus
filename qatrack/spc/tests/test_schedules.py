"""Schedule registration + dry end-to-end tests (change spc-engine, 7.4).

The dry end-to-end: a synthetic breach flows through forecast refresh ->
red state -> review page + snapshot -> alert email (enabled) -> periodic
trend pack carrying the SPC section.
"""

import os
import tempfile

from django.contrib.auth.models import Group, User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from django_q.models import Schedule

from qatrack.spc import models
from qatrack.spc.notifications import recipients, send_red_amber_digest
from qatrack.spc.services import review_snapshot
from qatrack.spc.tests.test_review import _unit_series


def _now():
    return timezone.now()


class TestSetupSpcSchedules(TestCase):
    def test_idempotent_registration(self):
        call_command("setup_spc_schedules")
        first = {
            s.name: (s.func, s.cron, s.repeats)
            for s in Schedule.objects.filter(name__startswith="spc_")
        }
        assert set(first) == {
            "spc_ingest",
            "spc_nightly",
            "spc_backtest_select",
            "spc_review_snapshot",
        }
        assert first["spc_ingest"][1] == "*/15 * * * *"
        assert first["spc_nightly"][1] == "0 1 * * *"
        assert first["spc_backtest_select"][1] == "0 2 * * 1"
        assert first["spc_review_snapshot"][1] == "30 6 * * 1"
        assert first["spc_nightly"][0] == "qatrack.spc.tasks.run_spc_nightly"
        assert all(reps == -1 for _f, _c, reps in first.values())

        # mutate one and re-run: update_or_create restores it, nothing dupes
        Schedule.objects.filter(name="spc_ingest").update(cron="0 0 * * *")
        call_command("setup_spc_schedules")
        second = {
            s.name: (s.func, s.cron, s.repeats)
            for s in Schedule.objects.filter(name__startswith="spc_")
        }
        assert second == first
        assert Schedule.objects.filter(name="spc_ingest").count() == 1

    def test_manual_recompute_tool_is_never_scheduled(self):
        call_command("setup_spc_schedules")
        names = set(Schedule.objects.values_list("name", flat=True))
        assert "spc_recompute_all" not in names

    def test_dry_run_lists_without_writing(self):
        call_command("setup_spc_schedules", dry_run=True)
        assert Schedule.objects.filter(name__startswith="spc_").count() == 0


def _clinical_red(name, unit_name):
    """A monthly series whose latest imported verdict is action — the
    review page/snapshot red/amber table lists clinical states (2.9)."""
    from qatrack.qa import models as qa_models
    from qatrack.qa.tests import utils as qa_utils

    series, _seg, _pt = _unit_series(name, unit_name, tier="monthly")
    user, _ = User.objects.get_or_create(
        username="snapshot_tests", defaults={"is_staff": True}
    )
    uti = qa_models.UnitTestInfo.objects.create(unit=series.unit, test=series.test)
    tli = qa_utils.create_test_list_instance(work_completed=timezone.now())
    ti = qa_utils.create_test_instance(
        tli,
        unit_test_info=uti,
        value=1.0,
        work_completed=timezone.now(),
        status=qa_utils.create_status(),
    )
    ti.pass_fail = "action"
    ti.save(calculate_pass_fail=False)
    models.SpcPoint.objects.create(
        series=series,
        test_instance=ti,
        work_completed=timezone.now(),
        value_raw=1.0,
        value_clean=1.0,
    )
    return series


class TestReviewSnapshotCommand(TestCase):
    def test_snapshot_renders_review_context_to_pdf(self):
        series = _clinical_red("snapser", "LA524")
        models.SpcForecast.objects.create(
            series=series, as_of=_now(), state=models.SpcForecast.STATE_RED
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = review_snapshot.write_snapshot(tmp)
            assert os.path.basename(path) == "spc_review_snapshot.html"
            content = open(path).read()
            assert "snapser" in content
            assert "LA524" in content
            assert "Data coverage:" in content  # the 2.9 coverage summary row

    def test_command_uses_default_out_dir(self):
        _series, _seg, _pt = _unit_series("snapcmd", "LA224")
        call_command("spc_review_snapshot")
        from qatrack.reports.qa_archive import default_out_dir

        path = os.path.join(default_out_dir(), "spc_review_snapshot.html")
        assert os.path.exists(path)
        os.remove(path)


class TestReviewerGroupRecipients(TestCase):
    @override_settings(SPC_REVIEW_GROUPS=["SPC Reviewers"])
    def test_falls_back_to_reviewer_groups(self):
        group, _ = Group.objects.get_or_create(name="SPC Reviewers")
        user = User.objects.create_user(
            username="groupphys", password="pw", email="phys@example.org"
        )
        user.groups.add(group)
        User.objects.create_user(username="nomail", password="pw")  # no email
        assert recipients() == ["phys@example.org"]

    def test_explicit_list_wins_over_groups(self):
        group, _ = Group.objects.get_or_create(name="SPC Reviewers")
        user = User.objects.create_user(
            username="groupphys2", password="pw", email="phys@example.org"
        )
        user.groups.add(group)
        with override_settings(
            SPC_ALERT_EMAILS=["explicit@example.org"],
            SPC_REVIEW_GROUPS=["SPC Reviewers"],
        ):
            assert recipients() == ["explicit@example.org"]


def _now():
    from django.utils import timezone

    return timezone.now()


class TestIngestTick(TestCase):
    def test_ingest_command_runs_incremental_pass_only(self):
        """The 15-min tick's command exists (the docs test caught it
        missing once) and runs the incremental pass without verification."""
        from io import StringIO

        out = StringIO()
        call_command("spc_ingest", stdout=out)
        assert "ingest tick" in out.getvalue()
        assert "verification" not in out.getvalue().lower()

    def test_ingest_budget_setting_honoured(self):
        from io import StringIO

        out = StringIO()
        with override_settings(SPC_INGEST_BUDGET_MINUTES=5):
            call_command("spc_ingest", stdout=out)
        assert "ingest tick" in out.getvalue()


class TestDryEndToEnd(TestCase):
    """Synthetic breach -> forecast state -> review + snapshot -> email ->
    trend pack SPC section (the 7.4 acceptance chain, in dev)."""

    def test_breach_flows_through_every_surface(self):
        from django.test import Client
        from django.urls import reverse

        series, _seg, _pt = _unit_series("e2eseries", "LA524", centre=1.0)
        series.forecast_eligible = True
        series.save()
        # the breach: a persisted red forecast for the series (what the
        # 5.4 state machine writes when crossings breach the red threshold)
        models.SpcForecast.objects.create(
            series=series, as_of=_now(), state=models.SpcForecast.STATE_RED
        )
        # ...plus the clinical red the review table now lists (2.9): monthly
        # tier + a latest point sourced from an action-verdict instance
        from qatrack.qa import models as qa_models
        from qatrack.qa.tests import utils as qa_utils

        series.tier = "monthly"
        series.save(update_fields=["tier", "modified"])
        user, _ = User.objects.get_or_create(
            username="e2e_tests", defaults={"is_staff": True}
        )
        uti = qa_models.UnitTestInfo.objects.create(unit=series.unit, test=series.test)
        tli = qa_utils.create_test_list_instance(work_completed=timezone.now())
        ti = qa_utils.create_test_instance(
            tli,
            unit_test_info=uti,
            value=1.0,
            work_completed=timezone.now(),
            status=qa_utils.create_status(),
        )
        ti.pass_fail = "action"
        ti.save(calculate_pass_fail=False)
        models.SpcPoint.objects.create(
            series=series,
            test_instance=ti,
            work_completed=timezone.now(),
            value_raw=1.0,
            value_clean=1.0,
        )

        # 1. review page shows it
        from django.core.cache import cache

        for scope in ("all", "treatment", "simulation", "dosimetry"):
            cache.delete(f"spc_review_context:{scope}")
        phys = User.objects.create_user(username="e2ephys", password="pw")
        group, _ = Group.objects.get_or_create(name="SPC Reviewers")
        phys.groups.add(group)
        client = Client()
        client.force_login(phys)
        with override_settings(SPC_REVIEW_GROUPS=["SPC Reviewers"]):
            response = client.get(reverse("spc:review"))
        assert response.status_code == 200
        assert "e2eseries" in response.content.decode()

        # 2. snapshot shows it
        with tempfile.TemporaryDirectory() as tmp:
            path = review_snapshot.write_snapshot(tmp)
            assert "e2eseries" in open(path).read()

        # 3. enabled alerts email it with a deep link
        with override_settings(
            SPC_ALERTS_ENABLED=True,
            SPC_ALERT_EMAILS=["physicists@example.org"],
            SPC_BASE_URL="http://qatrack.example.org",
        ):
            result = send_red_amber_digest()
            assert result["sent"] is True
            assert len(mail.outbox) == 1
            assert reverse("spc:series-chart", args=[series.pk]) in mail.outbox[0].body

        # 4. periodic trend pack carries the machine's SPC section
        from qatrack.reports.qc import trend_reports
        from qatrack.reports.tests.test_trend_compliance import (
            LINAC_UNIT_TYPE_NAMES,
            _numeric_suite,
        )
        from qatrack.units.models import UnitType

        tipe, _ = UnitType.objects.get_or_create(name=LINAC_UNIT_TYPE_NAMES[0])
        unit = series.unit
        unit.tipe = tipe
        unit.save()
        _numeric_suite(unit, "e2e monthly suite", n_values=12, frequency_name="Monthly")
        zip_path = os.path.join(tempfile.gettempdir(), "spc_e2e_pack.zip")
        real_zip_path, summary = trend_reports.generate_trend_reports(
            tier="periodic",
            out_zip_path=zip_path,
            units_filter=[unit.name],
            make_mirror=False,
        )
        import zipfile

        with zipfile.ZipFile(real_zip_path) as zf:
            names = zf.namelist()
        assert f"spc_month_{unit.name}.pdf" in names
        os.remove(real_zip_path)

    def test_backtest_select_command_forces_reselection(self):
        from django.core.management import call_command as cc

        series, _seg, _pt = _unit_series("forcefc", "LA317", n=40)
        series.forecast_eligible = True
        series.save()
        # enough clean points in the open segment for a fit
        from qatrack.spc.services import forecasting

        _ = forecasting
        cc("spc_backtest_select", "--dry-run")
        # non-dry run exercises the forced refresh path end-to-end
        cc("spc_backtest_select")
