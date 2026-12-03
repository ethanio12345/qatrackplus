"""The nightly SPC engine pass (change spc-engine, task 5.5 / design D5+D8).

Sequence: full ingest pass → incremental re-segmentation via the 3.16 nightly
service (append-path pass + rolling verification slice, one budget) →
forecast refresh (backtest + selection + crossings + red/amber for every
forecast-eligible series) → fleet stats (geometry median/MAD) → VA-share
scan (imported events) → weekly review snapshot (lands with the reporting
surface, task 6.2; currently a logged no-op hook).

Runs detached from the task queue (``qatrack/spc/tasks.py`` spawns it); the
verification-slice + ingest budget carries over from
``SPC_NIGHTLY_BUDGET_MINUTES``. Safe to re-run: every stage is idempotent
(diff-limited writes, segment-keyed selection, update_or_create fleet rows).
"""

from django.core.management.base import BaseCommand

from qatrack.spc.services import fleet, forecasting, nightly


class Command(BaseCommand):
    help = "SPC nightly: ingest, verification slice, forecasts, fleet stats, share scan"

    def add_arguments(self, parser):
        parser.add_argument("--budget-min", type=float, default=None)
        parser.add_argument("--skip-ingest", action="store_true")
        parser.add_argument("--skip-verify", action="store_true")
        parser.add_argument("--skip-forecasts", action="store_true")
        parser.add_argument("--skip-fleet", action="store_true")
        parser.add_argument("--skip-scan", action="store_true")

    def handle(self, *args, **options):
        summary = {}

        # 1 + 2: ingest pass and incremental re-segmentation + verification
        # slice — the 3.16 service, one budget across both
        summary["nightly"] = nightly.run_nightly(
            budget_minutes_value=options["budget_min"],
            skip_ingest=options["skip_ingest"],
            skip_verify=options["skip_verify"],
            stdout=self.stdout,
        )

        # 3: forecast refresh — selection + crossings + red/amber per
        # forecast-eligible series (5.2–5.4)
        if not options["skip_forecasts"]:
            summary["forecasts"] = forecasting.refresh_series_forecasts()
            self.stdout.write(
                f"forecast refresh: {summary['forecasts']['refreshed']} series"
            )
            # red/amber digest — no-op unless SPC_ALERTS_ENABLED (6.4)
            from qatrack.spc import notifications

            summary["alerts"] = notifications.send_red_amber_digest()
            self.stdout.write(f"alerts: {summary['alerts']}")

        # 4: fleet deviation stats (geometry median/MAD, task 5.5/6.3)
        if not options["skip_fleet"]:
            summary["fleet"] = fleet.refresh_fleet_stats()
            self.stdout.write(
                f"fleet stats: {summary['fleet']['rows']} family-date rows "
                f"({summary['fleet']['families']} families)"
            )

        # 5: VA-share scan (imported events; strictly read-only on shares)
        if not options["skip_scan"]:
            try:
                from qatrack.spc.services.checkxml_scan import Scanner

                summary["scan"] = Scanner().scan(dry_run=False, stdout=None)
                self.stdout.write(
                    f"share scan: {summary['scan'].get('created', 0)} new events"
                )
            except (
                Exception
            ) as exc:  # noqa: BLE001 — shares down must not kill the night
                summary["scan"] = {"error": str(exc)}
                self.stderr.write(f"share scan failed: {exc}")

        # 6: weekly review snapshot has its own Mon 06:30 schedule (7.4),
        # writing pdf/spc_review_snapshot.html for the 04:00 drive mirror
        summary["snapshot"] = {"scheduled": "spc_review_snapshot Mon 06:30"}

        self.stdout.write(f"spc_nightly complete: {summary}")
