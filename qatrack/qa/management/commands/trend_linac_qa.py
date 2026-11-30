"""Generate the trend report packs (daily constancy and/or periodic roll-ups).

Companion to ``archive_linac_qa`` / ``daily_qa_bundle``; runs synchronously
(the django-q entry point ``run_trend_linac_qa`` spawns this command detached).
"""

from django.core.management.base import BaseCommand

from qatrack.reports import qa_archive
from qatrack.reports.qc import trend_reports


class Command(BaseCommand):
    help = (
        "Generate QA trend reports: per-unit Levey-Jennings control charts with "
        "SPC flags (baseline limits, drift, CUSUM) plus per-unit history CSVs, "
        "packaged into a zip and mirrored to the network drive."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--cadence",
            type=str,
            default="daily",
            choices=("daily", "periodic", "both"),
            help="Which tier to render: daily constancy (default), periodic "
            "monthly/quarterly/annual roll-ups, or both.",
        )
        parser.add_argument(
            "--lookback-days",
            type=int,
            default=None,
            help="History window in days (default: 395 daily / 795 periodic).",
        )
        parser.add_argument(
            "--units",
            type=str,
            default=None,
            help="Comma-separated unit-name filter (e.g. 'Coast: 2361,LA524').",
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
            help="List the units/UTCs that would render without rendering.",
        )

    def handle(self, *args, **opts):
        units_filter = None
        if opts["units"]:
            units_filter = [u.strip() for u in opts["units"].split(",") if u.strip()]

        tiers = {
            "daily": ["daily"],
            "periodic": ["periodic"],
            "both": ["daily", "periodic"],
        }[opts["cadence"]]

        for tier in tiers:
            if opts["dry_run"]:
                pairs = trend_reports.select_units_and_utcs(tier, units_filter)
                self.stdout.write(
                    "Tier '%s': %d unit(s) would render:" % (tier, len(pairs))
                )
                for unit, utc in pairs:
                    self.stdout.write("  %-25s %s" % (unit.name, utc.name))
                continue

            zip_path, summary = trend_reports.generate_trend_reports(
                tier=tier,
                out_zip_path=opts["out_dir"] or qa_archive.default_out_dir(),
                lookback_days=opts["lookback_days"],
                units_filter=units_filter,
                make_mirror=not opts["no_mirror"],
            )
            self.stdout.write(
                self.style.SUCCESS(
                    "Trend reports (%s): %d unit(s) rendered, %d skipped, "
                    "%d action / %d warn flags -> %s"
                    % (
                        tier,
                        summary["count"],
                        len(summary["skipped"]),
                        summary["n_action"],
                        summary["n_warn"],
                        zip_path,
                    )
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
                self._email(zip_path, summary, opts["email"])

    def _email(self, zip_path, summary, group):
        recipients = qa_archive.recipients_for_group(group)
        if not recipients:
            self.stderr.write(
                self.style.ERROR(
                    "No recipients found in group %r; email not sent." % group
                )
            )
            return
        title = "QA Trend Reports (%s)" % summary["tier"]
        headline = "%d action / %d warn flag(s) across %d unit(s)" % (
            summary["n_action"],
            summary["n_warn"],
            summary["count"],
        )
        attached = qa_archive.email_report_pack(
            zip_path, recipients, summary, title=title, headline=headline
        )
        if attached:
            self.stdout.write(
                self.style.SUCCESS(
                    "Trend reports emailed (attached) to %d recipient(s)."
                    % len(recipients)
                )
            )
        else:
            self.stdout.write(
                self.style.WARNING(
                    "Trend reports too large to attach; emailed on-site link to %d recipient(s)."
                    % len(recipients)
                )
            )
