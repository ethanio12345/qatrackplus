"""Weekly FULL backtest + model re-selection (change spc-engine, task 7.4).

The nightly forecast refresh is a cheap no-op while a persisted selection
remains valid for its segment; this forced weekly pass re-runs the backtest
grid and re-selects the model for every forecast-eligible series, so the
selections can drift with the data at a controlled cadence.
"""

from django.core.management.base import BaseCommand

from qatrack.spc.services import forecasting


class Command(BaseCommand):
    help = "Weekly forced backtest + model re-selection over eligible series"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Count eligible series without re-selecting.",
        )

    def handle(self, *args, **options):
        if options["dry_run"]:
            n = forecasting.models.SpcSeries.objects.filter(
                enabled=True, forecast_eligible=True
            ).count()
            self.stdout.write(f"dry run: {n} eligible series would be re-selected")
            return
        summary = forecasting.refresh_series_forecasts(force=True)
        self.stdout.write(f"forced re-selection: {summary['refreshed']} series")
