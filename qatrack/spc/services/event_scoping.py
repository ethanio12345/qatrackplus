"""Event scoping: which series an MPC re-baseline event applies to (A3 fix).

Scanner events carry a ``check_type`` like ``BeamCheckTemplate6xFFF`` or
``GeometryCheckTemplate6xMVkVEnhancedCouch``. A re-baseline of ONE template
family is not machine-wide: the daily-constancy, chamber, CT and MRI series
of the unit must keep their history unsplit. This maps the template family
(and its energy token) onto the affected series:

* ``BeamCheckTemplate{E}``            → ``beamgroup_*`` at energy E
* ``GeometryCheckTemplate{...}``      → ``isocentergroup_*`` + ``gantrygroup_*``
  (``...EnhancedCouch`` variants also cover ``couchgroup_*``)
* ``CollimationCheckTemplate{E}`` /
  ``EnhancedMLCCheckTemplate{E}``     → ``collimationgroup_*`` at energy E
  plus the individual-leaf series (``collimationdevicesgroup_*``)
* ``CouchCheckTemplate{E}``           → ``couchgroup_*`` at energy E
* unknown template                    → every MPC-family series of the unit
  (superset fallback; an unscoped event beats a wrongly-narrow one)

Energy tokens normalise to the series' ``energy`` attribute (``6xFFF`` →
``6xfff``, ``6xMVkV`` → ``6x``).
"""

import re

from django.db.models import Q

from qatrack.spc import models

FAMILY_PREFIXES = {
    "beam": ["beamgroup_"],
    "geometry": ["isocentergroup_", "gantrygroup_"],
    "enhancedmlc": ["collimationgroup_", "collimationdevicesgroup_"],
    "collimation": ["collimationgroup_", "collimationdevicesgroup_"],
    "couch": ["couchgroup_"],
}

# couch is included by the EnhancedCouch geometry variant
COUCH_TOKEN = "couch"

ENERGY_RE = re.compile(r"^(6|9|10|12|15|18)(xfff|x|e)")

# every MPC-family metric prefix (fallback for unknown templates)
MPC_FAMILY_PREFIXES = sorted(
    {p for prefixes in FAMILY_PREFIXES.values() for p in prefixes}
)


def parse_template(check_type):
    """``(family, energy)`` from a template ID; ``(None, None)`` if unknown."""
    if "CheckTemplate" not in (check_type or ""):
        return None, None
    family, token = check_type.split("CheckTemplate", 1)
    family = family.lower()
    match = ENERGY_RE.match(token.lower())
    energy = match.group(0) if match else ""
    # templates write 6xFFF / 10xFFF; series energies are 6fff / 10fff
    energy = energy.replace("xfff", "fff")
    return family, energy


def rebaseline_series_qs(unit, check_type):
    """The series of ``unit`` a re-baseline of ``check_type`` applies to."""
    family, energy = parse_template(check_type)
    prefixes = FAMILY_PREFIXES.get(family, MPC_FAMILY_PREFIXES)
    if family == "geometry" and COUCH_TOKEN in (check_type or "").lower():
        prefixes = prefixes + ["couchgroup_"]

    query = Q()
    for prefix in prefixes:
        query |= Q(slug__contains=f":{prefix}")
    if energy:
        query &= Q(slug__contains=f"_{energy}:")
    return models.SpcSeries.objects.filter(unit=unit).filter(query).distinct()


def scope_event(event):
    """Attach the affected-series M2M for a re-baseline event (idempotent)."""
    if event.type != models.SpcEvent.TYPE_MPC_REBASELINE:
        return 0
    series = list(rebaseline_series_qs(event.unit, event.check_type))
    event.affected_series.set(series)
    return len(series)


def scope_existing_events():
    """Backfill scoping for already-imported re-baseline events."""
    scoped = 0
    total = 0
    for event in models.SpcEvent.objects.filter(
        type=models.SpcEvent.TYPE_MPC_REBASELINE,
        source=models.SpcEvent.SOURCE_CHECK_XML,
    ):
        total += 1
        scoped += scope_event(event)
    return {"events": total, "series_scoped": scoped}
