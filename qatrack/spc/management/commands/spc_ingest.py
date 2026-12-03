"""15-min incremental ingest tick (change spc-engine, 3.15/3.16 + 7.4).

The scheduled append-path ingest: series with new points since their
watermark, most recently touched first. NO verification slice — the full
nightly (:command:`spc_nightly`) owns re-verification inside its budget.
Safe to re-run and cheap when there is nothing new (qcpump cycles ~25 min
vs this 15-min tick, so many ticks find nothing — that is normal).
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from qatrack.spc.services import nightly


class Command(BaseCommand):
    help = "SPC incremental ingest tick (no verification slice)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--budget-min",
            type=float,
            default=None,
            help=(
                "Time budget in minutes (default SPC_INGEST_BUDGET_MINUTES, "
                "else the nightly budget)"
            ),
        )

    def handle(self, *args, **options):
        budget = options["budget_min"]
        if budget is None:
            budget = getattr(settings, "SPC_INGEST_BUDGET_MINUTES", None)
        summary = nightly.run_nightly(
            budget_minutes_value=budget,
            skip_verify=True,
            stdout=self.stdout,
        )
        ingest = summary.get("ingest") or {}
        self.stdout.write(
            f"ingest tick: {ingest.get('series', 0)} series, "
            f"{ingest.get('points', 0)} points"
        )
