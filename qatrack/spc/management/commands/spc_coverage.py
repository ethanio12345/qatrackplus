"""Read-only data-coverage report (change spc-clinical-boards, task 0.3).

Counts tracked readings without an analysis point per scope area (direct
per-series anti-join; ~30 s across the registry) and prints the per-area
report that also feeds the weekly assessment's coverage summary. A nonzero
report means the ingest cannot reach readings that arrived after their
series' watermark passed them — run the catch-up (ingest tick / backfill)
until this reports zero.

Purely read-only: no series, point or instance row is written.
"""

import time

from django.core.management.base import BaseCommand

from qatrack.spc.scope import load_scope
from qatrack.spc.services.coverage import coverage_by_area


class Command(BaseCommand):
    help = (
        "Report tracked SPC readings without an analysis point, per scope "
        "area (read-only)"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--areas",
            default="",
            help="Comma-separated area names to restrict to (default: all)",
        )
        parser.add_argument(
            "--detail",
            action="store_true",
            help="List each gapped series slug with its missing count",
        )

    def handle(self, *args, **options):
        area_names = {a.strip() for a in options["areas"].split(",") if a.strip()}
        known = {a.name for a in load_scope()[1]}
        if area_names - known:
            self.stderr.write(
                f"Unknown areas: {sorted(area_names - known)}; known: {sorted(known)}"
            )
            return

        started = time.time()
        rows, total_missing, total_series = coverage_by_area(
            wanted_areas=area_names or None, detail=options["detail"]
        )
        self.stdout.write(
            f"SPC coverage (read-only, {total_series} tracked series): "
            f"{total_missing} readings without an analysis point"
        )
        for row in rows:
            if not row["gapped"]:
                continue
            self.stdout.write(
                f"  {row['area']:<16} series={row['gapped']:<6} missing={row['missing']}"
            )
            for slug, missing in row["series_detail"]:
                self.stdout.write(f"    {slug}  {missing}")
        if not total_missing:
            self.stdout.write("  clean: every tracked reading has an analysis point")
        self.stdout.write(
            f"total: {total_missing} missing readings "
            f"[{time.time() - started:.0f}s]"
        )
