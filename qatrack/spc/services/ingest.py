"""Ingestion service: watermark-polling append of cleaned points (design D3).

Series identity is (unit, test, derived_kind). Ingestion selects TestInstances
for the series' (unit, test) newer than the series watermark, applies the
physical-range plausibility filter (Hampel is applied within segments during the
nightly re-segmentation pass), appends ``SpcPoint`` rows and, for individual-leaf
series, computes the per-session bank-mean residual into a derived series.
"""

import logging
import statistics

from django.db import transaction

from qatrack.qa import models as qa_models
from qatrack.spc import models
from qatrack.spc.scope import LEAF_RE, hampel_defaults

logger = logging.getLogger(__name__)


def series_slug(unit, test=None, kind=models.SpcSeries.KIND_RAW, source_pk=None):
    if kind == models.SpcSeries.KIND_RAW:
        return f"u{unit.number}:{test.slug}:{kind}"
    return f"u{unit.number}:src{source_pk}:{kind}"


def ensure_series(
    unit,
    test,
    spec=None,
    kind=models.SpcSeries.KIND_RAW,
    source_series=None,
    transform=None,
):
    """Get-or-create a series (idempotent); refresh mutable config on existing rows."""
    slug = series_slug(
        unit, test, kind=kind, source_pk=source_series.pk if source_series else None
    )
    defaults = {
        "unit": unit,
        "test": test if kind == models.SpcSeries.KIND_RAW else None,
        "derived_kind": kind,
        "source_series": source_series,
        "transform": transform,
        "name": (
            test.name
            if test is not None
            else (source_series.name if source_series else slug)
        )
        + ("" if kind == models.SpcSeries.KIND_RAW else f" [{kind}]"),
        "tier": (
            spec.tier
            if spec
            else (source_series.tier if source_series else models.SpcSeries.TIER_DAILY)
        ),
        "plausibility": merged_plausibility(spec),
        "forecast_levels": spec.forecast_levels if spec else None,
        "forecast_eligible": bool(spec.forecast_eligible) if spec else False,
        "fleet_eligible": bool(spec.fleet_eligible) if spec else False,
        "energy": (
            spec.energy if spec else (source_series.energy if source_series else "")
        ),
        "metric_family": (
            spec.metric_family
            if spec
            else (source_series.metric_family if source_series else "")
        ),
    }
    series, created = models.SpcSeries.objects.get_or_create(
        slug=slug, defaults=defaults
    )
    if not created and spec is not None:
        changed = []
        for field, value in (
            ("tier", defaults["tier"]),
            ("plausibility", defaults["plausibility"]),
            ("forecast_levels", defaults["forecast_levels"]),
            ("forecast_eligible", defaults["forecast_eligible"]),
            ("fleet_eligible", defaults["fleet_eligible"]),
        ):
            if getattr(series, field) != value:
                setattr(series, field, value)
                changed.append(field)
        if changed:
            series.save(update_fields=changed + ["modified"])
    return series, created


def merged_plausibility(spec):
    merged = dict(hampel_defaults())
    if spec is not None and spec.plausibility:
        merged.update(spec.plausibility)
    return merged or None


def new_instances_queryset(series):
    """TestInstances newer than the series watermark, oldest first."""
    qs = (
        qa_models.TestInstance.objects.filter(
            unit_test_info__unit=series.unit,
            unit_test_info__test=series.test,
            value__isnull=False,
            skipped=False,
        )
        .exclude(test_list_instance__isnull=True)
        .order_by("work_completed", "pk")
    )
    if series.last_watermark is not None:
        qs = qs.filter(work_completed__gt=series.last_watermark)
    return qs


def newest_held_time(series):
    """``work_completed`` of the series' newest held point (None when empty)."""
    return (
        series.points.order_by("-work_completed")
        .values_list("work_completed", flat=True)
        .first()
    )


def catchup_instances_queryset(series, newest_held=None):
    """Instances of the series' (unit, test) with NO analysis point yet
    (anti-join on the point FK) — the backdated catch-up path (design D12).

    Sessions imported into QATrack after the watermark passed their date are
    invisible to the watermark poll forever; this queryset selects every
    qualifying instance without an SpcPoint regardless of the watermark,
    bounded above by the series' newest held point. The watermark path owns
    everything strictly newer than the watermark, and the watermark always
    equals the newest held point after a successful visit, so the two paths
    partition the qualifying history exactly. Idempotency is enforced by the
    ``(series, test_instance)`` unique constraint plus the dedup-first
    insert, so re-running never creates a second point per instance.
    """
    if newest_held is None:
        newest_held = newest_held_time(series)
    qs = (
        qa_models.TestInstance.objects.filter(
            unit_test_info__unit=series.unit,
            unit_test_info__test=series.test,
            value__isnull=False,
            skipped=False,
        )
        .exclude(test_list_instance__isnull=True)
        .filter(spc_points__isnull=True)
        .order_by("work_completed", "pk")
    )
    if newest_held is not None:
        qs = qs.filter(work_completed__lte=newest_held)
    return qs


def _physical_range_ok(series, value):
    cfg = series.plausibility or {}
    vmin, vmax = cfg.get("min"), cfg.get("max")
    if vmin is not None and value < vmin:
        return False
    if vmax is not None and value > vmax:
        return False
    return True


@transaction.atomic
def ingest_series(series, limit=None):
    """Append points for one series.

    Returns ``{"points", "filtered", "derived", "catchup", "resegmented"}``:
    ``catchup`` counts points recovered from below the watermark (backdated
    catch-up), ``resegmented`` is 1 when the merged history was rebuilt in
    full because the insertion sat inside held history (design D12).
    """
    stats = {
        "series": series.slug,
        "points": 0,
        "filtered": 0,
        "derived": 0,
        "catchup": 0,
        "resegmented": 0,
    }
    if not series.enabled or series.test is None:
        return stats
    newest_held = newest_held_time(series)
    instances = list(new_instances_queryset(series))
    # Backdated catch-up (design D12): merge in qualifying instances that
    # have no point yet even though they sit at/below the newest held point
    # (late batch imports). One chronological batch keeps the insert and the
    # downstream evaluation identical for both paths.
    catchup = list(catchup_instances_queryset(series, newest_held=newest_held))
    if catchup:
        seen = {ti.pk for ti in instances}
        instances.extend(ti for ti in catchup if ti.pk not in seen)
        instances.sort(key=lambda ti: (ti.work_completed, ti.pk))
    if limit:
        instances = instances[:limit]
    max_wc = series.last_watermark
    if not instances:
        # Nothing qualifying. Most commonly a series whose data was
        # bulk-backfilled before the myQA cleanup flagged those instances
        # skipped/empty: the queryset is now permanently empty, so max_wc
        # could never be derived and the tick re-visited the series forever
        # (thousands of series were stuck watermark-None this way). Stamp
        # from the newest point already held — future instances newer than
        # it are still caught. Zero-point series stay unstamped so backdated
        # catch-up entries are never missed.
        if series.last_watermark is None:
            last = (
                series.points.order_by("-work_completed")
                .values_list("work_completed", flat=True)
                .first()
            )
            if last is not None:
                series.last_watermark = last
                series.save(update_fields=["last_watermark", "modified"])
        return stats
    # Dedup-first: build rows only for instances the backfill has not
    # already covered. Until a watermark-None series' first stamp lands,
    # every pass re-polled its whole history — rebuilding every point row
    # via bulk_create(ignore_conflicts) AND re-running PELT on each visit.
    existing = set(
        models.SpcPoint.objects.filter(
            series=series, test_instance_id__in=[ti.pk for ti in instances]
        ).values_list("test_instance_id", flat=True)
    )
    batch = []  # test_list_instance ids touched, for leaf-residual recomputation
    new_points = []
    resegment = False  # an insertion landed inside held history
    for ti in instances:
        if max_wc is None or ti.work_completed > max_wc:
            max_wc = ti.work_completed
        if ti.pk in existing:
            continue
        backdated = newest_held is not None and ti.work_completed <= newest_held
        resegment = resegment or backdated
        stats["catchup"] += int(backdated)
        value = ti.value
        ok_range = _physical_range_ok(series, value)
        new_points.append(
            models.SpcPoint(
                series=series,
                test_instance=ti,
                work_completed=ti.work_completed,
                value_raw=value,
                value_clean=value if ok_range else None,
                filtered=not ok_range,
                filter_reason="" if ok_range else "physical range",
            )
        )
        stats["points"] += 1
        if not ok_range:
            stats["filtered"] += 1
        if LEAF_RE.search(series.test.slug or ""):
            batch.append(ti.test_list_instance_id)
    if new_points:
        # bulk path (design D9/D4): one insert for the batch instead of a row
        # per session — dedup-safe via the (series, test_instance) constraint
        models.SpcPoint.objects.bulk_create(
            new_points, batch_size=2000, ignore_conflicts=True
        )
    if batch:
        stats["derived"] = append_bank_residuals_for_tli(series.unit, set(batch))
    if max_wc is not None and (
        series.last_watermark is None or max_wc > series.last_watermark
    ):
        series.last_watermark = max_wc
        series.save(update_fields=["last_watermark", "modified"])

    # Detection (design D9): the append path evaluates only the open segment
    # (tail recompute); the full path runs when an event changed the series'
    # segmentation (events.py calls it explicitly). Derived series (leaf bank
    # residuals) touched by this ingest are recomputed too.
    # NOTHING CHANGED -> nothing to evaluate: the tail recompute reloads the
    # whole open slice and re-runs PELT, so calling it on a no-op ingest made
    # every 15-min tick cost ~1.7 s/series across the whole registry.
    if new_points or stats["derived"]:
        from qatrack.spc.services.recompute import (
            recompute_series,
            recompute_series_tail,
        )

        if resegment:
            # The insertion sits inside held history: the tail path would
            # treat it as an append and leave baselines/segments/signals
            # stale across the inserted region, so rebuild the merged
            # history in full (design D12). This stays inside the ingest
            # transaction — a failure rolls the inserted points back too,
            # and the next visit retries the catch-up from scratch.
            recompute_series(series)
            stats["resegmented"] = 1
        else:
            recompute_series_tail(series)
        for derived in series.derived_series.all():
            if resegment:
                recompute_series(derived)
            else:
                recompute_series_tail(derived)
    return stats


def append_bank_residuals_for_tli(unit, tli_ids):
    """Recompute per-session leaf-minus-bank-mean residuals for the given TLIs.

    The bank mean spans *all* leaf series of the same (unit, TLI, position, bank),
    so this is computed TLI-centrically across series, not per series. Residual
    points are recomputed (overwritten) on each pass so they converge as sibling
    leaf series ingest.
    """
    created = 0
    for tli_id in tli_ids:
        raw_points = (
            models.SpcPoint.objects.filter(
                series__unit=unit,
                series__derived_kind=models.SpcSeries.KIND_RAW,
                series__enabled=True,
                test_instance__test_list_instance_id=tli_id,
                filtered=False,
                test_instance__isnull=False,
            )
            .exclude(series__test__slug="")
            .select_related("series", "series__test", "test_instance")
        )
        groups, matched = {}, []
        for p in raw_points:
            m = LEAF_RE.search(p.series.test.slug or "")
            if not m:
                continue
            key = (m.group("position"), m.group("bank").lower())
            groups.setdefault(key, []).append(p.value_clean)
            matched.append((m, p))
        for m, p in matched:
            key = (m.group("position"), m.group("bank").lower())
            values = [v for v in groups[key] if v is not None]
            if p.value_clean is None or not values:
                continue
            derived, _ = ensure_series(
                unit,
                test=None,
                kind=models.SpcSeries.KIND_BANK_RESIDUAL,
                source_series=p.series,
                transform={"kind": "bank_residual", "group": ["position", "bank"]},
            )
            if derived.tier != p.series.tier:
                derived.tier = p.series.tier
                derived.save(update_fields=["tier", "modified"])
            residual = p.value_clean - statistics.fmean(values)
            _, was_created = models.SpcPoint.objects.update_or_create(
                series=derived,
                test_instance=p.test_instance,
                defaults={
                    "work_completed": p.work_completed,
                    "value_raw": residual,
                    "value_clean": residual,
                    "filtered": False,
                    "filter_reason": "",
                },
            )
            created += int(was_created)
    return created


def ingest_all(include_disabled=False):
    """Ingest every enabled series; returns aggregate stats."""
    qs = models.SpcSeries.objects.select_related("unit", "test").order_by("pk")
    if not include_disabled:
        qs = qs.filter(enabled=True)
    totals = {"series": 0, "points": 0, "filtered": 0, "derived": 0}
    for series in qs:
        stats = ingest_series(series)
        totals["series"] += 1
        for key in ("points", "filtered", "derived"):
            totals[key] += stats[key]
    logger.info("SPC ingest totals: %s", totals)
    return totals
