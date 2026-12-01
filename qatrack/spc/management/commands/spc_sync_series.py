"""Create/update the SPC series registry from the declarative scope."""

from django.core.management.base import BaseCommand

from qatrack.qa import models as qa_models
from qatrack.spc.scope import load_scope, resolve_series_spec
from qatrack.spc.services.ingest import ensure_series, series_slug


class Command(BaseCommand):
    help = "Sync SpcSeries rows from scope.yaml (idempotent; --dry-run to preview)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Report without writing"
        )
        parser.add_argument(
            "--areas", default="", help="Comma-separated area names to restrict to"
        )

    def handle(self, *args, **options):
        dry = options["dry_run"]
        wanted_areas = {a.strip() for a in options["areas"].split(",") if a.strip()}
        _, areas = load_scope()
        area_names = {a.name for a in areas}
        if wanted_areas - area_names:
            self.stderr.write(
                f"Unknown areas: {sorted(wanted_areas - area_names)}; known: {sorted(area_names)}"
            )
            return

        utcs = qa_models.UnitTestCollection.objects.select_related("unit", "frequency")
        created = updated = untracked = tracked = 0
        per_area = {}  # area name -> set of distinct series slugs (first UTC wins)
        seen = set()  # slugs already ensured: later UTCs must not re-spec them
        for utc in utcs.iterator():
            tests_object = utc.tests_object  # generic FK: TestList or TestListCycle
            if tests_object is None or not isinstance(tests_object, qa_models.TestList):
                continue  # cycles are out of scope for the registry
            memberships = qa_models.TestListMembership.objects.filter(
                test_list=tests_object
            ).select_related("test")
            for membership in memberships.iterator():
                spec = resolve_series_spec(utc.unit, utc, membership.test)
                if spec is None:
                    untracked += 1
                    continue
                if wanted_areas and spec.area.name not in wanted_areas:
                    continue
                slug = series_slug(utc.unit, membership.test)
                if slug in seen:
                    # Same (unit, test) reachable via several UTCs/list versions.
                    # First (lowest-pk UTC) wins so the stored spec — tier,
                    # plausibility, forecast flags — is deterministic and the
                    # per-area report matches the DB exactly.
                    continue
                tracked += 1
                seen.add(slug)
                per_area.setdefault(spec.area.name, set()).add(slug)
                if dry:
                    continue
                _, was_created = ensure_series(utc.unit, membership.test, spec)
                if was_created:
                    created += 1
                else:
                    updated += 1

        total_distinct = sum(len(slugs) for slugs in per_area.values())
        mode = "would create" if dry else "created"
        self.stdout.write(
            f"spc_sync_series{' (dry-run)' if dry else ''}: {mode}={created} updated={updated} "
            f"tracked={tracked} untracked={untracked} distinct_series={total_distinct}"
        )
        if dry:
            for name, slugs in sorted(per_area.items()):
                self.stdout.write(f"  {name:<16} {len(slugs)}")
