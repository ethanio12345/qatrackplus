"""Register django-q Schedules for the PDF report production suite.

Creates/updates:

* **Linac QA Archive Monthly** and **Daily Constancy PDF Bundle (Monthly)** —
  cron ``0 7 1 * *`` (1st of month 07:00), mirroring the myQA Schedule #7
  pattern.
* **QA Compliance Report Weekly** — cron ``0 7 2 * *`` (Tuesday 07:00).
* **Constancy Trends Daily** — cron ``0 19 * * *`` (19:00 daily, after the
  18:00 myQA Daily import).
* **Periodic Trends Monthly** — cron ``0 8 1 * *`` (1st of month 08:00).

By default the rendered zips are written to the ``pdf`` folder (see
``qatrack.reports.qa_archive.default_out_dir``) and **no email is sent**.

Safe to re-run (idempotent upsert by name).
"""

from django.core.management.base import BaseCommand
from django.utils import timezone
from django_q.models import Schedule

ARCHIVE_SCHEDULE = {
    "name": "Linac QA Archive Monthly",
    "func": "qatrack.reports.tasks.run_linac_qa_archive",
}

DAILY_SCHEDULE = {
    "name": "Daily Constancy PDF Bundle (Monthly)",
    "func": "qatrack.reports.tasks.run_daily_qa_bundle",
}

CRON_STRING = "0 7 1 * *"  # 07:00 on day 1 of each month

# Trend & compliance report schedules (2026-10 trend/compliance suite):
#   * compliance weekly Tuesday 07:00
#   * constancy trends daily 19:00 (after the 18:00 myQA Daily import)
#   * periodic trend roll-ups on the 1st of the month 08:00 (after the archive)
TREND_SCHEDULES = (
    {
        "name": "QA Compliance Report Weekly",
        "func": "qatrack.reports.tasks.run_qa_compliance_report",
        "cron": "0 7 2 * *",
    },
    {
        "name": "Constancy Trends Daily",
        "func": "qatrack.reports.tasks.run_trend_linac_qa",
        "cron": "0 19 * * *",
        "kwargs_default": '"cadence": "daily"',
    },
    {
        "name": "Periodic Trends Monthly",
        "func": "qatrack.reports.tasks.run_trend_linac_qa",
        "cron": "0 8 1 * *",
        "kwargs_default": '"cadence": "periodic"',
    },
)


class Command(BaseCommand):
    help = (
        "Create/update django-q Schedules for monthly linac QA PDF production "
        "(cron %s). Writes zips to a pdf folder; no email unless --email-group."
    ) % CRON_STRING

    def add_arguments(self, parser):
        parser.add_argument(
            "--out-dir",
            type=str,
            default=None,
            help="Folder to write the zips into (default: <repo>/pdf).",
        )
        parser.add_argument(
            "--email-group",
            type=str,
            default=None,
            help="Also email the zip to this Group name (default: no email).",
        )
        parser.add_argument(
            "--window",
            type=str,
            default="lastmonth",
            help="Window arg passed to the tasks (default: lastmonth).",
        )

    def _kwargs(self, opts, extra_default=None, include_window=True):
        # Only bake out_dir into the schedule if explicitly given; otherwise let
        # the entry point resolve default_out_dir() at runtime so each
        # environment (dev/prod) writes to its own <repo>/pdf folder.
        # ``include_window`` is False for the trend/compliance entry points,
        # which do not accept a ``window`` kwarg.
        parts = []
        if extra_default:
            parts.append(extra_default)
        if include_window:
            parts.append('"window": "%s"' % opts["window"])
        if opts.get("out_dir"):
            parts.append('"out_dir": "%s"' % opts["out_dir"])
        if opts.get("email_group"):
            parts.append('"email_group": "%s"' % opts["email_group"])
        return "{%s}" % ", ".join(parts)

    def _upsert(self, cfg, kwargs, cron):
        obj, created = Schedule.objects.update_or_create(
            name=cfg["name"],
            defaults={
                "func": cfg["func"],
                "schedule_type": Schedule.CRON,
                "cron": cron,
                "repeats": -1,
                "kwargs": kwargs,
                "next_run": timezone.now(),
            },
        )
        self.stdout.write(
            self.style.SUCCESS(
                "%s schedule %s (cron %s, kwargs=%s)"
                % ("Created" if created else "Updated", obj.name, cron, kwargs)
            )
        )

    def handle(self, *args, **opts):
        kwargs = self._kwargs(opts)
        self._upsert(ARCHIVE_SCHEDULE, kwargs, CRON_STRING)
        self._upsert(DAILY_SCHEDULE, kwargs, CRON_STRING)
        for cfg in TREND_SCHEDULES:
            trend_kwargs = self._kwargs(
                opts, extra_default=cfg.get("kwargs_default"), include_window=False
            )
            self._upsert(cfg, trend_kwargs, cfg["cron"])
        self.stdout.write(
            "Schedules registered (2 monthly at %s; compliance weekly; trends "
            "daily/monthly). Review in Django admin (/admin/django_q/schedule/)."
            % CRON_STRING
        )
