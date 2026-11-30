"""Generate the QA compliance & oversight report (Package A).

Runs synchronously (queries + small tables; renders in seconds). The django-q
entry point ``run_qa_compliance_report`` spawns this command detached anyway
for consistency with the other report commands.
"""

from django.core.management.base import BaseCommand

from qatrack.reports import qa_archive
from qatrack.reports.qc import compliance


class Command(BaseCommand):
    help = (
        "Generate the QA compliance report: due/overdue QC, completion "
        "compliance, review backlog, instrument QC status and the MPPG 8.b "
        "conformance matrix. Writes PDF + section CSVs into a zip (default "
        "<repo>/pdf) and mirrors to the network drive."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--window-days",
            type=int,
            default=compliance.DEFAULT_COMPLIANCE_WINDOW_DAYS,
            help="Completion-compliance window in days (default: 90).",
        )
        parser.add_argument(
            "--email",
            type=str,
            default=None,
            help="Email the resulting zip to this Group name (size guard applies).",
        )
        parser.add_argument(
            "--out-dir",
            type=str,
            default=None,
            help="Write the resulting zip to this directory (default: <repo>/pdf).",
        )
        parser.add_argument(
            "--no-mirror",
            action="store_true",
            default=False,
            help="Skip the best-effort copy to the network-drive mirror.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Print section row counts without rendering.",
        )

    def handle(self, *args, **opts):
        if opts["dry_run"]:
            counts = {
                "due/overdue": len(compliance.due_overdue_rows()),
                "completion rows": len(
                    compliance.completion_compliance_rows(opts["window_days"])
                ),
                "review backlog": len(compliance.review_backlog_rows()),
                "instrument QC": len(compliance.instrument_qc_rows()),
                "MPPG 8.b rows": len(compliance.mppg8b_conformance_rows()),
            }
            for name, n in counts.items():
                self.stdout.write("  %-16s %d row(s)" % (name, n))
            return

        zip_path, summary = compliance.generate_compliance_report(
            out_zip_path=opts["out_dir"] or qa_archive.default_out_dir(),
            window_days=opts["window_days"],
            make_mirror=not opts["no_mirror"],
        )
        self.stdout.write(
            self.style.SUCCESS(
                "QA compliance report -> %s (%d overdue, %d unreviewed)"
                % (zip_path, summary["n_overdue"], summary["n_backlog"])
            )
        )
        if not opts["no_mirror"]:
            mirror = qa_archive.copy_to_mirror(zip_path)
            if mirror:
                self.stdout.write(self.style.SUCCESS("Mirrored to %s" % mirror))
            else:
                self.stdout.write(
                    self.style.WARNING(
                        "Mirror copy skipped (network drive unavailable?)"
                    )
                )

        if opts["email"]:
            recipients = qa_archive.recipients_for_group(opts["email"])
            if not recipients:
                self.stderr.write(
                    self.style.ERROR(
                        "No recipients found in group %r; email not sent."
                        % opts["email"]
                    )
                )
            else:
                title = "QA Compliance Report"
                headline = "%d overdue suite(s), %d unreviewed session(s)" % (
                    summary["n_overdue"],
                    summary["n_backlog"],
                )
                attached = qa_archive.email_report_pack(
                    zip_path, recipients, summary, title=title, headline=headline
                )
                if attached:
                    self.stdout.write(
                        self.style.SUCCESS(
                            "Compliance report emailed to %d recipient(s)."
                            % len(recipients)
                        )
                    )
                else:
                    self.stdout.write(
                        self.style.WARNING(
                            "Compliance zip too large to attach; on-site link emailed."
                        )
                    )
