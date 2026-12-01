"""Candidate-event inference from unexplained change points (D4 inference / 4.3).

A *statistical* boundary (``SpcSegment`` with ``source=change_point`` and no
linked event) marks a real process step nobody has explained yet. Inference
groups those boundaries per (unit, date) — a calibration shifts many series of
one machine on one day — and creates ``candidate`` events (``source=inferred``)
for the ones not already covered by an imported event.

Each candidate then gets a ±2-day coincidence scan over the unit's test list
instances:

* **monthly dosimetry** TLIs (``5.Tmt.Linac.M.*Dosimetry*``) — the machine was
  likely calibrated/adjusted around the monthly QA session;
* **Down Day** TLIs (``5.Tmt.Linac.F - Down Day``) — service happened;
* **TLI comments** — physicists often note "reset baseline"/"after cal".

The scan feeds both the suggested event type and the likelihood ranking used by
the weekly review (candidates that coincide with a monthly session sort first,
so likely calibrations surface at the top).

Idempotency: a boundary is *covered* — and therefore not re-proposed — while
any non-void event of any source exists for the unit within ±2 days. Voiding
(un-doing) an event releases its date for re-inference.
"""

import datetime

from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from django_comments.models import Comment

from qatrack.qa.models import TestListInstance
from qatrack.spc import models

COINCIDENCE_WINDOW_DAYS = 2

# UTC-name fragments that identify the coincidence kinds (checked lowercase)
DOWN_DAY_TOKEN = "down day"
MONTHLY_PREFIX = "5.tmt.linac.m"
DOSIMETRY_TOKEN = "dosimetry"

#: event sources that *explain* a boundary (imported or human-entered)
EXPLAINING_SOURCES = (
    models.SpcEvent.SOURCE_CHECK_XML,
    models.SpcEvent.SOURCE_UPGRADE_BACKUP,
    models.SpcEvent.SOURCE_MANUAL,
    models.SpcEvent.SOURCE_INFERRED,
)


def local_date(dt):
    """Calendar date of an aware datetime in the site timezone."""
    if timezone.is_aware(dt):
        return timezone.localtime(dt).date()
    return dt.date()


def _window(date, window=COINCIDENCE_WINDOW_DAYS):
    return date - datetime.timedelta(days=window), date + datetime.timedelta(
        days=window
    )


def unexplained_boundaries(unit=None, window=COINCIDENCE_WINDOW_DAYS):
    """Statistical change-point boundaries with no imported explanation.

    Returns ``{(unit, date): [series, ...]}`` where every series has a
    ``change_point`` segment starting on that date. Boundaries within ±
    ``window`` days of an imported (check_xml / upgrade_backup / manual)
    non-void event are considered explained and left out; inferred candidates
    are filtered later, in :func:`infer_candidates`, so the review stays raw.
    """
    qs = models.SpcSegment.objects.filter(
        source=models.SpcSegment.SOURCE_CHANGE_POINT,
        event__isnull=True,
    ).select_related("series", "series__unit")
    if unit is not None:
        qs = qs.filter(series__unit=unit)

    grouped = {}
    for seg in qs.order_by("valid_from"):
        grouped.setdefault((seg.series.unit, local_date(seg.valid_from)), []).append(
            seg.series
        )

    return {
        key: series_list
        for key, series_list in grouped.items()
        if not _covered(key[0], key[1], sources=EXPLAINING_SOURCES, window=window)
    }


def _covered(unit, date, sources, window=COINCIDENCE_WINDOW_DAYS):
    """Is this (unit, date) boundary already explained within the window?

    Void events never cover — undoing an event releases its date again.
    """
    start, end = _window(date, window)
    return (
        models.SpcEvent.objects.filter(
            unit=unit,
            date__range=(start, end),
            source__in=sources,
        )
        .exclude(status=models.SpcEvent.STATUS_VOID)
        .exists()
    )


def _classify_utc(name):
    """Coincidence kind for a UTC name (or None when it isn't one we scan)."""
    lowered = (name or "").lower()
    if DOWN_DAY_TOKEN in lowered:
        return "down_day"
    if lowered.startswith(MONTHLY_PREFIX):
        if DOSIMETRY_TOKEN in lowered:
            return "monthly_dosimetry"
        return "monthly_other"
    return None


def coincidence_scan(unit, date, window=COINCIDENCE_WINDOW_DAYS):
    """TLI-based coincidences near ``(unit, date)``.

    Returns a list of dicts ``{kind, date, detail, tli_pk}`` covering monthly
    dosimetry TLIs, Down Day TLIs and TLI comments within ± ``window`` days.
    """
    start, end = _window(date, window)
    tlis = (
        TestListInstance.objects.filter(
            unit_test_collection__unit=unit,
            work_completed__date__gte=start,
            work_completed__date__lte=end,
        )
        .exclude(work_completed__isnull=True)
        .select_related("unit_test_collection")
        .order_by("work_completed")
    )

    tli_content_type = ContentType.objects.get_for_model(TestListInstance)
    commented_pks = set(
        Comment.objects.filter(
            content_type=tli_content_type,
            object_pk__in=[str(pk) for pk in tlis.values_list("pk", flat=True)],
        ).values_list("object_pk", flat=True)
    )

    found = []
    for tli in tlis:
        utc_name = tli.unit_test_collection.name or ""
        kind = _classify_utc(utc_name)
        date_seen = local_date(tli.work_completed)
        if kind is not None:
            found.append(
                {
                    "kind": kind,
                    "date": date_seen,
                    "detail": utc_name,
                    "tli_pk": tli.pk,
                }
            )
        if str(tli.pk) in commented_pks:
            text = "see TLI comments"
            first = (
                Comment.objects.filter(
                    content_type=tli_content_type, object_pk=str(tli.pk)
                )
                .order_by("submit_date")
                .values_list("comment", flat=True)
                .first()
            )
            if first:
                text = str(first).strip()
            found.append(
                {
                    "kind": "comment",
                    "date": date_seen,
                    "detail": f"{utc_name}: {text[:120]}",
                    "tli_pk": tli.pk,
                }
            )
    return found


def suggest_type(coincidences):
    """Best-guess event type from the coincidence kinds found."""
    kinds = {c["kind"] for c in coincidences}
    if kinds & {"monthly_dosimetry", "monthly_other"}:
        # a step around a monthly QA session usually means the physicist
        # recalibrated output/energy from that session's results
        return models.SpcEvent.TYPE_MACHINE_CALIBRATION
    if "down_day" in kinds:
        return models.SpcEvent.TYPE_PLANNED_SERVICE
    return models.SpcEvent.TYPE_UNKNOWN


def _coincidence_note(coincidences):
    if not coincidences:
        return "No coincidences within ±%d days." % COINCIDENCE_WINDOW_DAYS
    labels = {
        "monthly_dosimetry": "Monthly dosimetry",
        "monthly_other": "Monthly QA",
        "down_day": "Down Day",
        "comment": "Comment",
    }
    parts = [
        "%s on %s (%s)" % (labels[c["kind"]], c["date"], c["detail"])
        for c in coincidences
    ]
    return "Coincidences (±%d d): %s" % (COINCIDENCE_WINDOW_DAYS, "; ".join(parts))


def infer_candidates(unit=None, dry_run=False, window=COINCIDENCE_WINDOW_DAYS):
    """Create ``candidate`` events for unexplained change-point boundaries.

    Oldest boundary first; each creation immediately covers neighbouring
    boundaries within the window, so one physical shift (detected on adjacent
    days in different series) yields one candidate. Returns the created
    ``SpcEvent`` list.
    """
    created = []
    boundaries = unexplained_boundaries(unit, window=window)
    for (unit_obj, date), series_list in sorted(
        boundaries.items(), key=lambda kv: (kv[0][1], kv[0][0].pk)
    ):
        # inferred candidates created moments ago also cover — re-check fresh
        if _covered(unit_obj, date, sources=EXPLAINING_SOURCES, window=window):
            continue
        coincidences = coincidence_scan(unit_obj, date, window=window)
        if dry_run:
            created.append(
                models.SpcEvent(
                    unit=unit_obj,
                    date=date,
                    type=suggest_type(coincidences),
                    source=models.SpcEvent.SOURCE_INFERRED,
                    status=models.SpcEvent.STATUS_CANDIDATE,
                    note=_coincidence_note(coincidences),
                )
            )
            continue
        event = models.SpcEvent.objects.create(
            unit=unit_obj,
            date=date,
            type=suggest_type(coincidences),
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
            note=_coincidence_note(coincidences),
        )
        event.affected_series.set(series_list)
        created.append(event)
    return created


def _boundary_magnitude(event):
    """Largest |centre delta| across the affected series' boundary segment."""
    magnitude = 0.0
    for series in event.affected_series.all():
        segments = list(series.segments.order_by("valid_from"))
        for seg in segments:
            if local_date(seg.valid_from) != event.date:
                continue
            prev = [s for s in segments if s.valid_from < seg.valid_from]
            if prev and seg.centre is not None and prev[-1].centre is not None:
                magnitude = max(magnitude, abs(seg.centre - prev[-1].centre))
    return magnitude


def candidate_context(event, window=COINCIDENCE_WINDOW_DAYS):
    """Ranking inputs for one candidate event."""
    coincidences = coincidence_scan(event.unit, event.date, window=window)
    has_monthly = any(c["kind"].startswith("monthly") for c in coincidences)
    return {
        "event": event,
        "coincidences": coincidences,
        "n_series": event.affected_series.count(),
        "magnitude": _boundary_magnitude(event),
        # monthly-QA coincidence first, any coincidence next, then breadth,
        # then size of the step — likely calibrations surface at the top
        "rank_key": (has_monthly, bool(coincidences), _boundary_magnitude(event)),
    }


def rank_candidates(events, window=COINCIDENCE_WINDOW_DAYS):
    """Context dicts for ``events`` sorted most-likely-explained first."""
    contexts = [candidate_context(e, window=window) for e in events]
    return sorted(contexts, key=lambda c: c["rank_key"], reverse=True)
