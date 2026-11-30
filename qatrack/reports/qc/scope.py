"""Shared scope rules for the trend & compliance reporting suite.

Centralises the "which units / test lists are in scope" decisions so every
report package (constancy trends, periodic trends, compliance, MPPG 8.b
conformance) selects data consistently.

Scope decisions (per physics team direction, 2026-10):

* **Ethos is out of scope.** The Ethos unit (LA317) and all ``5.Tmt.ET.*``
  test lists are excluded from every generated report.
* Daily trends cover the physics Daily Constancy lists (linacs + DXR + any
  other unit that has one). RT/MPC daily lists are NOT included here (the
  existing ``daily_qa_bundle`` report covers the RT list separately).
* Periodic trends cover Monthly/Quarterly/Semi-Annual/Annual suites plus the
  CT/MRI/HDR list families (which may use a Daily frequency).
"""

import logging

from django.db.models import Max, Q

from qatrack.qa import models
from qatrack.reports.qa_selection import get_linac_unit_type_names

logger = logging.getLogger("qatrack")

# Unit name fragments excluded from all trend/compliance reports (Ethos).
# Matched case-insensitively against the start of the unit name.
EXCLUDED_UNIT_PREFIXES = ("LA317",)

# Test list name prefixes excluded from all trend/compliance reports (Ethos).
EXCLUDED_LIST_PREFIXES = ("5.Tmt.ET",)

# Unit names that are organisational placeholders rather than equipment.
EXCLUDED_UNITS_EXACT = ("Admin",)

# List-name prefixes treated as "periodic" regardless of their Frequency
# (CT/MRI sim daily lists and HDR pretreatment QA are analysed on the periodic
# cadence; linac Daily Constancy lists are handled by the daily tier).
PERIODIC_LIST_PREFIXES = (
    "3.Sim.CT.",
    "3.Sim.MRI.",
    "5.Tmt.HDR.",
)

# Canonical periodic QA frequency names (mirrors qa_selection).
PERIODIC_FREQUENCIES = (
    "Monthly",
    "Quarterly",
    "Semi Annual",
    "Annual",
)

DAILY_CONSTANCY_PREFIX = "Daily Constancy"


def is_excluded_unit(unit_name):
    """Return True if ``unit_name`` is out of scope for trend/compliance reports."""
    lowered = (unit_name or "").lower()
    return (
        any(lowered.startswith(p.lower()) for p in EXCLUDED_UNIT_PREFIXES)
        or (unit_name or "") in EXCLUDED_UNITS_EXACT
    )


def is_excluded_list(list_name):
    """Return True if ``list_name`` is out of scope for trend/compliance reports."""
    lowered = (list_name or "").lower()
    return any(lowered.startswith(p.lower()) for p in EXCLUDED_LIST_PREFIXES)


def trendable_units():
    """Return active Units in scope for trend reports (linacs + sims + HDR + DXR...).

    Selection: every active unit except excluded ones (Ethos, Admin).
    Instruments (chambers, thermometers, ...) are included because the periodic
    tier covers their Quarterly/Annual calibration suites; callers that only
    want treatment machines should filter further (e.g.
    :func:`treatment_units`).
    """
    names = models.Unit.objects.filter(active=True).values_list("name", flat=True)
    excluded = {n for n in names if is_excluded_unit(n)}
    return (
        models.Unit.objects.filter(active=True)
        .exclude(name__in=excluded)
        .order_by("name")
    )


def treatment_units():
    """Return active treatment/ imaging-simulation Units (linac unit types only)."""
    return (
        models.Unit.objects.filter(
            active=True, type__name__in=get_linac_unit_type_names()
        )
        .exclude(name__in=_excluded_unit_names())
        .order_by("name")
    )


def _excluded_unit_names():
    names = models.Unit.objects.filter(active=True).values_list("name", flat=True)
    return {n for n in names if is_excluded_unit(n)}


def _utc_queryset(**filters):
    """Base UTC queryset with unit/list scope exclusions applied."""
    qs = models.UnitTestCollection.objects.filter(
        active=True, unit__active=True, **filters
    )
    # Exclude Ethos lists and excluded units via name filters evaluated in
    # Python-friendly SQL: build Q objects for the known prefixes.
    excluded_list_q = Q()
    for prefix in EXCLUDED_LIST_PREFIXES:
        excluded_list_q |= Q(name__istartswith=prefix)
    excluded_unit_q = Q()
    for prefix in EXCLUDED_UNIT_PREFIXES:
        excluded_unit_q |= Q(unit__name__istartswith=prefix)
    excluded_unit_q |= Q(unit__name__in=EXCLUDED_UNITS_EXACT)
    return qs.exclude(excluded_list_q).exclude(excluded_unit_q)


def daily_constancy_utcs():
    """Return (unit, utc) pairs for each unit's current Daily Constancy suite.

    "Current" = the active Daily Constancy UTC with the most recent data, per
    unit (several units have legacy duplicate suites). Reuses the daily-bundle
    resolver so the override YAML stays authoritative.
    """
    from qatrack.reports.qc.daily_bundle import resolve_current_daily_constancy_utc

    pairs = []
    for unit in trendable_units():
        utc = resolve_current_daily_constancy_utc(unit)
        if utc is not None:
            pairs.append((unit, utc))
    return pairs


def periodic_utcs(min_last_lookback_days=400):
    """Return active periodic UTCs with data within the lookback window.

    Includes Monthly/Quarterly/Semi-Annual/Annual suites plus the CT/MRI/HDR
    families regardless of frequency. Suites with no TestListInstances in the
    last ``min_last_lookback_days`` days are skipped (keeps dormant instrument
    units and test lists out of the reports).
    """
    cutoff = Max("testlistinstance__work_completed")
    qs = _utc_queryset().annotate(last_wc=cutoff).filter(last_wc__isnull=False)

    freq_q = Q(frequency__name__in=PERIODIC_FREQUENCIES)
    prefix_q = Q()
    for prefix in PERIODIC_LIST_PREFIXES:
        prefix_q |= Q(name__istartswith=prefix)
    qs = qs.filter(freq_q | prefix_q)

    from django.utils import timezone

    cutoff_dt = timezone.now() - timezone.timedelta(days=min_last_lookback_days)
    return qs.filter(last_wc__gte=cutoff_dt).select_related(
        "unit", "frequency", "content_type"
    )
