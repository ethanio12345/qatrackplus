"""Retrospective validation report (change spc-engine, task 7.1).

Read-only analysis of the live SPC state: Check.xml re-baseline positive
controls, known-episode flagging, hazard filtering on decommissioned units,
the candidate false-alarm rate, and the per-method backtest table. Writes
``pdf/spc_validate_report.md`` (mirrored by the 04:00 cron) and prints the
summary. Exit code 0 regardless of target outcomes — the report documents
them for the 7.3 sign-off.
"""

import os

from django.core.management.base import BaseCommand

from qatrack.reports.qa_archive import default_out_dir
from qatrack.spc.services import validation


class Command(BaseCommand):
    help = "SPC retrospective validation report (7.1)"

    def handle(self, *args, **options):
        report = validation.run_validation()
        text = validation.render_report(report)

        out_dir = default_out_dir()
        path = os.path.join(out_dir, "spc_validate_report.md")
        with open(path, "w") as f:
            f.write(text)
        self.stdout.write(text)
        self.stdout.write(f"\nreport written to {path}")
