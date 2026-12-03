"""Weekly review snapshot (change spc-engine, task 7.4).

Renders the physics review page to ``pdf/spc_review_snapshot.html`` (the
same context the live view shows); the 04:00 ``mirror_artifacts.sh`` cron
carries it to the physics drive.
"""

from django.core.management.base import BaseCommand

from qatrack.reports.qa_archive import default_out_dir
from qatrack.spc.services import review_snapshot


class Command(BaseCommand):
    help = "Render the weekly review snapshot for the drive mirror"

    def handle(self, *args, **options):
        path = review_snapshot.write_snapshot(default_out_dir())
        self.stdout.write(f"review snapshot written to {path}")
