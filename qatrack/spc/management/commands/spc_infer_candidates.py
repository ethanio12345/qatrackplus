"""Create candidate events from unexplained change points (task 4.3)."""

from django.core.management.base import BaseCommand

from qatrack.qa.models import Unit
from qatrack.spc.services import inference


class Command(BaseCommand):
    help = (
        "Infer candidate SpcEvents from statistical change-point boundaries "
        "with a ±2-day TLI coincidence scan (design D4 inference)"
    )

    def add_arguments(self, parser):
        parser.add_argument("--unit", default="", help="Unit name filter")
        parser.add_argument("--dry-run", action="store_true", help="Create nothing")

    def handle(self, *args, **options):
        unit = None
        if options["unit"]:
            unit = Unit.objects.filter(name=options["unit"]).first()
            if unit is None:
                self.stderr.write(f"No unit named {options['unit']!r}")
                return

        if options["dry_run"]:
            boundaries = inference.unexplained_boundaries(unit)
            self.stdout.write(f"{len(boundaries)} unexplained boundary date(s)")
            for (unit_obj, date), series_list in sorted(
                boundaries.items(), key=lambda kv: (kv[0][1], kv[0][0].pk)
            ):
                coincidences = inference.coincidence_scan(unit_obj, date)
                self.stdout.write(
                    f"  {unit_obj.name} {date}: {len(series_list)} series, "
                    f"{len(coincidences)} coincidence(s), "
                    f"suggested type {inference.suggest_type(coincidences)}"
                )
            return

        created = inference.infer_candidates(unit=unit)
        self.stdout.write(f"candidate events created: {len(created)}")
        for ctx in inference.rank_candidates(created):
            event = ctx["event"]
            self.stdout.write(
                f"  {event.unit.name} {event.date} [{event.type}] "
                f"{ctx['n_series']} series, {len(ctx['coincidences'])} coincidence(s)"
            )
