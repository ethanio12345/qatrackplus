"""Detect and correct centre-out-of-band tolerance references (spc-triage-
recalibration, task 1.2).

A series whose open segment centre sits beyond its action band — taken as a
difference from the UTI reference, percent bands converted at the reference —
while recent stored myQA verdicts PASS has a stale or convention-mismatched
reference (e.g. a symmetry series centred near 100 against a reference near
0), not a violation. Dry-run by default: lists candidates with the proposed
reference correction (band kept, re-centred on the stable reading). ``--apply``
writes QATrack+ Reference values only — the myQA side stays read-only.
"""

import os
from datetime import datetime

from django.core.management.base import BaseCommand

from qatrack.qa import models as qa_models
from qatrack.spc.services.catalog import offset_band_candidates


class Command(BaseCommand):
    help = (
        "List (dry-run) or correct tolerance references whose series' stable "
        "centre sits beyond the band while myQA verdicts pass."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the proposed reference corrections (default: dry-run).",
        )
        parser.add_argument(
            "--areas",
            default=None,
            help="Comma-separated scope area names (default: clinical lane).",
        )

    def handle(self, *args, **options):
        areas = options["areas"].split(",") if options["areas"] else None
        candidates = offset_band_candidates(areas)
        apply = options["apply"]

        lines = []
        title = (
            f"fix_spc_bands {'APPLY' if apply else 'DRY-RUN'} — "
            f"{datetime.now().isoformat(timespec='seconds')}"
        )
        lines.append(title)
        lines.append("=" * len(title))
        lines.append(f"{len(candidates)} candidate(s)\n")

        written = 0
        user = qa_models.User.objects.filter(is_superuser=True).order_by("pk").first()
        for row, series, centre, proposal in candidates:
            lines.append(
                f"{row['unit_name']} — {row['test_name']} [{row['area']}]\n"
                f"  centre={row['centre']} reference={row['reference']} "
                f"band={row['band']} ({row['tol_type']})"
            )
            lines.append(f"  proposal: {proposal['kind']} — {proposal['note']}")
            if proposal["kind"] != "reference":
                lines.append("  -> review-only, nothing written")
                continue
            lines.append(
                f"  -> reference {proposal['current_reference']} -> "
                f"{proposal['suggested_reference']}"
            )
            if apply:
                ref_obj = (
                    qa_models.UnitTestInfo.objects.filter(
                        unit=series.unit, test=series.test
                    )
                    .select_related("reference")
                    .first()
                    .reference
                )
                ref_obj.value = proposal["suggested_reference"]
                ref_obj.modified_by = user
                ref_obj.save()
                written += 1
                lines.append("  WRITTEN")

        if apply:
            lines.append(f"\n{written} reference correction(s) written")
        else:
            lines.append(
                "\ndry-run: nothing written. Review the list, then re-run "
                "with --apply to accept ALL reference proposals."
            )
        report = "\n".join(lines)
        self.stdout.write(report)

        pdf_dir = os.path.join(
            os.path.dirname(os.path.realpath(__file__)), "..", "..", "..", "..", "pdf"
        )
        log_path = os.path.join(pdf_dir, "spc_fix_spc_bands.log")
        try:
            with open(log_path, "a") as fh:
                fh.write(report + "\n\n")
        except OSError:
            pass  # pdf/ may not exist in some deployments; stdout is the record
