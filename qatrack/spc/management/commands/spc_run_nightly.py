"""Run the nightly SPC operations detached (task 3.16).

Incremental pass (append-path ingest, recency order) then the verification
slice (oldest ``last_full_check`` first), stopping at the budget. Task 5.5's
``spc_nightly`` extends this with the forecast refresh; schedules are
registered by ``setup_spc_schedules`` (task 7.4).
"""

from django.core.management.base import BaseCommand

from qatrack.spc.services.nightly import run_nightly


class Command(BaseCommand):
    help = "SPC nightly: incremental append-path pass + verification slice"

    def add_arguments(self, parser):
        parser.add_argument(
            "--budget-min",
            type=float,
            default=None,
            help="Overall time budget in minutes (default SPC_NIGHTLY_BUDGET_MINUTES / 45)",
        )
        parser.add_argument(
            "--verify-fraction",
            type=float,
            default=None,
            help="Fraction of the registry to fully re-verify (default SPC_VERIFY_FRACTION / 1/14)",
        )
        parser.add_argument("--skip-ingest", action="store_true")
        parser.add_argument("--skip-verify", action="store_true")

    def handle(self, *args, **options):
        result = run_nightly(
            budget_minutes_value=options["budget_min"],
            verify_fraction_value=options["verify_fraction"],
            skip_ingest=options["skip_ingest"],
            skip_verify=options["skip_verify"],
            stdout=self.stdout,
        )
        self.stdout.write(
            f"nightly done: ingest={result.get('ingest')}, "
            f"verification={result.get('verification')}"
        )
