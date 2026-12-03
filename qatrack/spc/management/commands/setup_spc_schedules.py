"""Register ALL SPC django-q schedules idempotently (change spc-engine, 7.4).

Schedules (design D7 §nightly contract):

* ``spc_ingest``          every 15 min — watermark-polling ingest tick
* ``spc_nightly``         01:00 daily — the engine pass (wraps the 3.16
                          nightly: ingest + verification slice, then forecast
                          refresh + fleet stats + share scan)
* ``spc_backtest_select`` Mon 02:00 — weekly FULL backtest + model
                          re-selection (nightly refresh is a no-op while a
                          selection stays valid for its segment)
* ``spc_review_snapshot`` Mon 06:30 — render the physics review page to pdf/
                          (the 04:00 mirror_artifacts.sh cron carries it to
                          the drive)
* monthly SPC section     NO schedule here: it rides the EXISTING
                          "Periodic Trends Monthly" trend-pack schedule
                          (1st of month 08:00, owned by
                          setup_qa_report_schedules) because
                          generate_trend_reports now defaults include_spc on
                          for the periodic tier. This command verifies that
                          schedule exists and warns if not.

Every entry is an update_or_create on the schedule NAME, so re-running this
command is safe (idempotent). ``spc_recompute_all`` is deliberately NOT
scheduled — it is the manual alignment tool.

Do NOT run this against production before the code deploy: prod's qcluster
runs the old checkout and would raise ImportError on these task paths at
every tick. Register at rollout, together with the alerts flip.
"""

from django.core.management.base import BaseCommand
from django_q.models import Schedule

SCHEDULES = [
    {
        "name": "spc_ingest",
        "func": "qatrack.spc.tasks.run_spc_ingest",
        "cron": "*/15 * * * *",
    },
    {
        "name": "spc_nightly",
        "func": "qatrack.spc.tasks.run_spc_nightly",
        "cron": "0 1 * * *",
    },
    {
        "name": "spc_backtest_select",
        "func": "qatrack.spc.tasks.run_spc_backtest_select",
        "cron": "0 2 * * 1",
    },
    {
        "name": "spc_review_snapshot",
        "func": "qatrack.spc.tasks.run_spc_review_snapshot",
        "cron": "30 6 * * 1",
    },
]

PERIODIC_TREND_SCHEDULE_NAME = "Periodic Trends Monthly"


class Command(BaseCommand):
    help = "Register all SPC django-q schedules idempotently (task 7.4)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the schedules that would be registered.",
        )

    def handle(self, *args, **options):
        for cfg in SCHEDULES:
            if options["dry_run"]:
                self.stdout.write(
                    f"would register {cfg['name']} ({cfg['func']}, cron {cfg['cron']})"
                )
                continue
            obj, created = Schedule.objects.update_or_create(
                name=cfg["name"],
                defaults={
                    "func": cfg["func"],
                    "schedule_type": Schedule.CRON,
                    "cron": cfg["cron"],
                    "repeats": -1,
                },
            )
            self.stdout.write(
                self.style.SUCCESS(
                    "%s schedule %s (cron %s)"
                    % ("Created" if created else "Updated", obj.name, obj.cron)
                )
            )

        # the monthly SPC section rides the periodic trend pack; verify only
        trend = Schedule.objects.filter(name=PERIODIC_TREND_SCHEDULE_NAME).first()
        if trend is None:
            self.stdout.write(
                self.style.WARNING(
                    f'"{PERIODIC_TREND_SCHEDULE_NAME}" not found — the monthly '
                    "SPC section rides that schedule; run setup_qa_report_schedules."
                )
            )
        else:
            self.stdout.write(
                f"monthly SPC section rides '{trend.name}' (cron {trend.cron}) — OK"
            )
