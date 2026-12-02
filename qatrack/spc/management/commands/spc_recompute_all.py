"""Full recompute pass over all enabled series (tasks 3.14/7.7).

One-off alignment: rebuilds every series' segments/baselines/signals under
the CURRENT engine semantics (settle-then-freeze, jump=10, event boundaries,
diff-limited writes). Series are processed oldest-last-watermark first so the
most recently pumped machines settle first. Safe to re-run: unchanged series
cost one query each (diff-limited persistence).
"""

import time

from django.core.management.base import BaseCommand

from qatrack.spc import models
from qatrack.spc.services.recompute import recompute_series


class Command(BaseCommand):
    help = "Recompute all enabled series under current engine semantics (7.7 alignment)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit", type=int, default=0, help="Stop after N series (0 = all)"
        )
        parser.add_argument(
            "--budget-min",
            type=float,
            default=0,
            help="Stop after N minutes (0 = no budget)",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        budget = options["budget_min"]
        started = time.monotonic()

        series_qs = models.SpcSeries.objects.filter(enabled=True).order_by(
            "last_watermark"
        )
        if limit:
            series_qs = series_qs[:limit]

        total = touched = 0
        points = signals = 0
        for series in series_qs.iterator():
            total += 1
            try:
                result = recompute_series(series)
            except (
                Exception
            ) as exc:  # noqa: BLE001 — one bad series must not stop the pass
                self.stderr.write(f"  {series.slug}: {type(exc).__name__}: {exc}")
                continue
            touched += 1
            points += result["points"]
            signals += result["signals"]
            if total % 200 == 0:
                elapsed = time.monotonic() - started
                self.stdout.write(
                    f"  {total} series done, {points} point-rows written, "
                    f"{signals} signals, {elapsed:.0f}s"
                )
            if budget and (time.monotonic() - started) > budget * 60:
                self.stdout.write(f"budget reached after {total} series — stopping")
                break

        self.stdout.write(
            f"recompute pass complete: {touched}/{total} series, "
            f"{points} point-rows written, {signals} signals, "
            f"{time.monotonic() - started:.0f}s"
        )
