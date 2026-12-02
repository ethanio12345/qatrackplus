"""Loader and resolver for the declarative SPC scope (``scope.yaml``).

Resolution is allowlist-based: a Test is tracked only if the UnitTestCollection's
test list name starts with a configured area prefix, the Test is numeric
(``Test.type == "simple"``), and an area matcher accepts it. HDR, task IDs,
string/boolean/upload tests and serials are therefore excluded by construction.
"""

import functools
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from qatrack.qa import models as qa_models

SCOPE_YAML = Path(__file__).with_name("scope.yaml")

ENERGY_RE = re.compile(
    r"(?:_per_|(?<!per)_)(6x|10x|18x|6e|9e|12e|15e|18e|6fff|10fff|[0-9]+hdt?se?|[0-9]+hd[xs]?|[0-9]+x)$",
    re.IGNORECASE,
)
LEAF_RE = re.compile(
    r"mlcposition(?P<position>\d+).*mlcleaves(?P<bank>[ab]).*mlcleaf(?P<leaf>\d+)",
    re.IGNORECASE,
)


@dataclass
class Matcher:
    slug_prefix: str = ""
    slug_regex: str = ""
    name_regex: str = ""
    forecast_eligible: bool | None = None
    forecast_levels: list | None = None
    fleet_eligible: bool | None = None
    plausibility: dict | None = None
    derived: dict | None = None

    def matches(self, test):
        if self.slug_prefix and test.slug.startswith(self.slug_prefix):
            return True
        if self.slug_regex and re.search(self.slug_regex, test.slug, re.IGNORECASE):
            return True
        if self.name_regex and re.search(
            self.name_regex, test.name or "", re.IGNORECASE
        ):
            return True
        return False


@dataclass
class Area:
    name: str
    list_prefix: str
    tier: str = "daily"
    tier_from_frequency: bool = False
    forecast_eligible: bool = False
    forecast_levels: list | None = None
    fleet_eligible: bool = False
    plausibility: dict | None = None
    matchers: list = field(default_factory=list)


@dataclass
class SeriesSpec:
    area: Area
    matcher: Matcher
    tier: str
    forecast_eligible: bool
    forecast_levels: list | None
    fleet_eligible: bool
    plausibility: dict | None
    derived: dict | None
    energy: str
    metric_family: str


@functools.lru_cache(maxsize=1)
def load_scope(path=None):
    """Parse ``scope.yaml`` into Area objects (cached per process)."""
    raw = yaml.safe_load((path or SCOPE_YAML).read_text())
    areas = []
    for a in raw.get("areas", []):
        matchers = [
            Matcher(**{k: v for k, v in m.items() if k in Matcher.__dataclass_fields__})
            for m in a.get("matchers", [])
        ]
        areas.append(
            Area(
                name=a["name"],
                list_prefix=a["list_prefix"],
                tier=a.get("tier", "daily"),
                tier_from_frequency=a.get("tier_from_frequency", False),
                forecast_eligible=a.get("forecast_eligible", False),
                forecast_levels=a.get("forecast_levels"),
                fleet_eligible=a.get("fleet_eligible", False),
                plausibility=a.get("plausibility"),
                matchers=matchers,
            )
        )
    return raw.get("defaults", {"hampel_window": 21, "hampel_k": 3.0}), areas


def energy_from_slug(slug):
    m = ENERGY_RE.search(slug or "")
    return m.group(1).lower() if m else ""


def metric_family_from_slug(slug):
    """Slug up to the energy marker — stable across energies for fleet grouping."""
    m = ENERGY_RE.search(slug or "")
    return (slug[: m.start()] if m else slug).rstrip("_").lower()


def frequency_tier(utc):
    name = (utc.frequency.name if utc.frequency else "") or ""
    return {
        "daily": "daily",
        "weekly": "weekly",
        "monthly": "monthly",
        "quarterly": "quarterly",
        "semi annual": "quarterly",
        "annual": "quarterly",
    }.get(name.strip().lower())


def resolve_series_spec(unit, utc, test):
    """Return a SeriesSpec for this unit/test under this UTC, or None if untracked."""
    if test.type != qa_models.SIMPLE:  # numeric tests only
        return None
    # UTC.name is the denormalised test list name (same convention the daily
    # bundle resolver uses, e.g. "MPC: Beam Checks").
    list_name = utc.name or ""
    defaults, areas = load_scope()
    for area in areas:
        if not list_name.startswith(area.list_prefix):
            continue
        for matcher in area.matchers:
            if not matcher.matches(test):
                continue
            tier = frequency_tier(utc) if area.tier_from_frequency else area.tier
            return SeriesSpec(
                area=area,
                matcher=matcher,
                tier=tier or area.tier,
                forecast_eligible=(
                    matcher.forecast_eligible
                    if matcher.forecast_eligible is not None
                    else area.forecast_eligible
                ),
                forecast_levels=matcher.forecast_levels or area.forecast_levels,
                fleet_eligible=(
                    matcher.fleet_eligible
                    if matcher.fleet_eligible is not None
                    else area.fleet_eligible
                ),
                plausibility=matcher.plausibility or area.plausibility,
                derived=matcher.derived,
                energy=energy_from_slug(test.slug),
                metric_family=metric_family_from_slug(test.slug),
            )
        return None  # area matched but no matcher accepted the test
    return None


def hampel_defaults():
    return load_scope()[0]


# module fallback used when the scope file carries no settle_points block
SETTLE_DEFAULTS = {"daily": 60, "weekly": 20, "monthly": 12, "quarterly": 6}


def settle_points(defaults=None):
    """Merged settle-then-freeze mapping (tier -> clean-point window).

    ``defaults`` is the scope defaults dict from :func:`load_scope`; a
    ``settle_points`` block there overrides the module fallback per tier.
    """
    cfg = (defaults or {}).get("settle_points") or {}
    merged = dict(SETTLE_DEFAULTS)
    for tier, value in cfg.items():
        merged[str(tier)] = int(value)
    return merged


def settle_count_for_tier(tier, defaults=None):
    return settle_points(defaults).get(tier, 60)
