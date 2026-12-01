"""Backfill SpcPoints from QA history (change spc-engine, 3.8).

One-off bulk ingestion per series: selects all in-scope TestInstances
(numeric, not skipped), applies the per-series physical-range filter and
bulk-creates SpcPoints (idempotent via the (series, test_instance) unique
constraint), then runs the recompute driver for segments/baselines/state.

``--dry-run`` is read-only: it reports the series/point/filtered counts the
real run would produce, per area, including the known hazard values
(99999, 499.96, 26096, 83.49) counted as filtered. The real run is long
(≈848k points + PELT per series) — run it detached:
``nohup uv run python manage.py spc_backfill --apply > pdf/spc_backfill.log 2>&1 &``
"""

import time

from django.core.management.base import BaseCommand
from django.db import transaction

from qatrack.qa import models as qa_models
from qatrack.spc import models
from qatrack.spc.services.ingest import _physical_range_ok
from qatrack.spc.services.recompute import recompute_series

BULK_BATCH = 5000


class Command(BaseCommand):
    help = "Backfill SpcPoints from QA history (task 3.8)"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Read-only counts")
        parser.add_argument(
            "--apply", action="store_true", help="Write points + recompute"
        )
        parser.add_argument(
            "--tiers",
            default="",
            help="Comma-separated tiers to restrict to (default: all)",
        )
        parser.add_argument(
            "--no-recompute",
            action="store_true",
            help="Create points only (skip the per-series recompute pass)",
        )

    def handle(self, *args, **options):
        dry = options["dry_run"]
        apply_mode = options["apply"]
        if dry == apply_mode:
            self.stderr.write("Pass exactly one of --dry-run / --apply")
            return
        wanted_tiers = {t.strip() for t in options["tiers"].split(",") if t.strip()}

        series_qs = models.SpcSeries.objects.filter(enabled=True).select_related(
            "unit", "test"
        )
        if wanted_tiers:
            series_qs = series_qs.filter(tier__in=wanted_tiers)

        total_series = series_qs.count()
        self.stdout.write(f"series in scope: {total_series}")

        if dry:
            self._dry_run(series_qs, total_series)
            return
        self._apply(series_qs, recompute=not options["no_recompute"])

    def _dry_run(self, series_qs, total_series):
        """Read-only census: points and filtered counts per tier."""
        per_tier = {}
        hazard_examples = {"83.49": 0, "499.96": 0, "26096": 0, "99999": 0}
        t0 = time.time()
        for series in series_qs.iterator():
            bucket = per_tier.setdefault(
                series.tier or "daily", {"series": 0, "points": 0, "filtered": 0}
            )
            bucket["series"] += 1
            qs = self._instances_for(series)
            bucket["points"] += qs.count()
            for value in qs.values_list("value", flat=True).iterator():
                if value is None:
                    continue
                if not _physical_range_ok(series, value):
                    bucket["filtered"] += 1
                    for known, count in hazard_examples.items():
                        if abs(value - float(known)) < 0.01:
                            hazard_examples[known] = count + 1
        elapsed = time.time() - t0
        total_points = total_filtered = 0
        for name in sorted(per_tier):
            bucket = per_tier[name]
            total_points += bucket["points"]
            total_filtered += bucket["filtered"]
            self.stdout.write(
                f"  {name:<12} series={bucket['series']:<6} points={bucket['points']:<8} "
                f"filtered={bucket['filtered']}"
            )
        self.stdout.write(
            f"dry-run total: series={total_series} points={total_points} "
            f"filtered={total_filtered} (hazard counts: {hazard_examples}) "
            f"[{elapsed:.0f}s]"
        )

    def _instances_for(self, series):
        if series.test is None:
            return qa_models.TestInstance.objects.none()
        return (
            qa_models.TestInstance.objects.filter(
                unit_test_info__unit=series.unit,
                unit_test_info__test=series.test,
                value__isnull=False,
                skipped=False,
                test_list_instance__work_completed__isnull=False,
            )
            .order_by("work_completed", "id")
            .only("id", "value", "work_completed", "test_list_instance_id")
        )

    def _apply(self, series_qs, recompute=True):
        created_total = 0
        t0 = time.time()
        for n, series in enumerate(series_qs.iterator(), start=1):
            with transaction.atomic():
                existing = set(
                    models.SpcPoint.objects.filter(series=series).values_list(
                        "test_instance_id", flat=True
                    )
                )
                batch = []
                for ti in self._instances_for(series).iterator():
                    if ti.pk in existing:
                        continue
                    ok_range = _physical_range_ok(series, ti.value)
                    batch.append(
                        models.SpcPoint(
                            series=series,
                            test_instance=ti,
                            work_completed=ti.work_completed,
                            value_raw=ti.value,
                            value_clean=ti.value if ok_range else None,
                            filtered=not ok_range,
                            filter_reason="" if ok_range else "physical range",
                        )
                    )
                    if len(batch) >= BULK_BATCH:
                        models.SpcPoint.objects.bulk_create(
                            batch, batch_size=BULK_BATCH, ignore_conflicts=True
                        )
                        created_total += len(batch)
                        batch = []
                if batch:
                    models.SpcPoint.objects.bulk_create(
                        batch, batch_size=BULK_BATCH, ignore_conflicts=True
                    )
                    created_total += len(batch)
            if recompute:
                recompute_series(series)
            if n % 100 == 0:
                self.stdout.write(
                    f"  {n} series done, {created_total} points, {time.time() - t0:.0f}s"
                )
        self.stdout.write(
            f"backfill complete: {created_total} points across {n} series "
            f"in {time.time() - t0:.0f}s"
        )
