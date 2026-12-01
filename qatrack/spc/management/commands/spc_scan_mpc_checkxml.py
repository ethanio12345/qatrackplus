"""Scan MPC Check.xml shares for re-baseline/upgrade events (task 4.1)."""

from django.core.management.base import BaseCommand, CommandError

from qatrack.spc.services.checkxml_scan import DEFAULT_STATE_DIR, Scanner


class Command(BaseCommand):
    help = "Scan MPC Check.xml shares for re-baseline/upgrade events (task 4.1)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--full", action="store_true", help="Ignore state, rescan all"
        )
        parser.add_argument("--shares", default="", help="Comma-separated share keys")
        parser.add_argument(
            "--dry-run", action="store_true", help="Report, create nothing"
        )
        parser.add_argument(
            "--state-dir", default=str(DEFAULT_STATE_DIR), help="Scan state directory"
        )
        parser.add_argument("--workers", type=int, default=32)

    def handle(self, *args, **options):
        shares = {s.strip() for s in options["shares"].split(",") if s.strip()} or None
        scanner = Scanner(state_dir=options["state_dir"], workers=options["workers"])
        if not scanner.machines:
            raise CommandError("No machines in the device map")
        result = scanner.scan(
            shares=shares,
            full=options["full"],
            dry_run=options["dry_run"],
            stdout=self.stdout,
        )
        self.stdout.write(f"events created: {result['events_created']}")
