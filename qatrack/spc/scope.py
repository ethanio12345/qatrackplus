"""Loader and resolver for the declarative SPC scope (``scope.yaml``).

Resolution is allowlist-based: a Test is tracked only if the UnitTestCollection's
test list name starts with a configured area prefix, the Test is numeric
(``Test.type == "simple"``), and an area matcher accepts it. HDR, task IDs,
string/boolean/upload tests and serials are therefore excluded by construction.
"""

import fnmatch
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
    raw = yaml.safe_load((path or SCOPE_YAML).read_text(encoding="utf-8"))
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


@dataclass
class DashboardClass:
    slug: str
    label: str
    unit_types: list


@dataclass
class DashboardConfig:
    classes: list
    hidden: list
    tiers: dict  # slug -> [fnmatch patterns] ("primary", "geometric"; rest → secondary)
    matrix: dict  # class slug -> [{label, patterns}] sentinel columns
    lanes: dict  # scope area name -> "clinical" | "mpc" (unknown → clinical)
    amber_rule: dict  # the recorded daily statistical amber rule (task 2.4)
    review_tiers: dict  # diagnostic/sentinel name regexes (triage-recal D5)


def _fnmatch_to_regex(pattern):
    """fnmatch pattern → anchored case-insensitive regex (for SQL __regex)."""
    out = []
    for ch in pattern.lower():
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return "^%s$" % "".join(out)


def patterns_to_regex(patterns):
    """Combined anchored regex matching ANY of the fnmatch patterns."""
    return "^(?:%s)$" % "|".join(_fnmatch_to_regex(p) for p in patterns)


def _series_text(metric_family, test_name):
    return "%s %s" % ((metric_family or "").lower(), (test_name or "").lower())


@functools.lru_cache(maxsize=1)
def load_dashboard_config(path=None):
    """Parse the ``dashboard:`` section of ``scope.yaml`` (cached).

    Returns a DashboardConfig: ``classes`` an ordered list of DashboardClass;
    ``hidden`` a list of unit-name prefixes whose series are excluded from
    DASHBOARD surfaces only (presentation hiding — the engine keeps tracking
    them); ``tiers`` maps metric tier → fnmatch patterns on metric_family
    (anything unmatched is "secondary"); ``matrix`` maps class slug → the
    sentinel columns shown on the landing page's machine × metric matrix;
    ``lanes`` maps scope area name → "clinical" | "mpc" (change
    spc-clinical-boards, design D1 — presentation-only lane split);
    ``review_tiers`` maps diagnostic/sentinel → name regexes (change
    spc-triage-recalibration, design D5 — unknown families are supporting).
    """
    raw = yaml.safe_load((path or SCOPE_YAML).read_text(encoding="utf-8"))
    dash = raw.get("dashboard", {}) or {}
    classes = []
    for slug, cfg in (dash.get("classes") or {}).items():
        classes.append(
            DashboardClass(
                slug=slug,
                label=cfg.get("label", slug.title()),
                unit_types=list(cfg.get("unit_types", [])),
            )
        )
    return DashboardConfig(
        classes=classes,
        hidden=list(dash.get("hidden_units", [])),
        tiers=dict(dash.get("tiers", {}) or {}),
        matrix=dict(dash.get("matrix", {}) or {}),
        lanes=dict(dash.get("lanes", {}) or {}),
        amber_rule=dict(dash.get("amber_rule", {}) or {}),
        review_tiers=dict(dash.get("review_tiers", {}) or {}),
    )


def lane_for_area(area_name):
    """'clinical' | 'mpc' for a scope area name (unknown areas → clinical)."""
    return load_dashboard_config().lanes.get(area_name, "clinical")


def areas_for_lane(lane):
    """Scope area names belonging to ``lane`` (unknown areas count as clinical)."""
    _, areas = load_scope()
    return [a.name for a in areas if lane_for_area(a.name) == lane]


#: the amber-rule record written under ``dashboard.amber_rule`` (task 2.4).
#: ``rule`` values: any_signal | limits_cusum_x1 | z2 | limits_cusum_x2 | x3
DEFAULT_AMBER_RULE = {
    "rule": "limits_cusum_x2",
    "consecutive": 2,
    "budget_mean_pct": 5.0,
    "budget_worst_day_pct": 10.0,
}


def amber_rule(config=None):
    """The recorded daily statistical amber rule, with its evidence.

    Merges the module default (the measured ``limits_cusum_x2`` choice,
    design D3) with whatever is recorded under ``dashboard.amber_rule`` —
    the loader never fails when the record is absent. ``consecutive`` falls
    back to the N in a ``limits_cusum_xN`` rule name. ``config`` defaults
    to the cached real scope config (tests pass an explicit one).
    """
    record = dict(DEFAULT_AMBER_RULE)
    if config is None:
        config = load_dashboard_config()
    override = dict(config.amber_rule or {})
    explicit_consecutive = override.get("consecutive")
    if override.get("rule") and override["rule"] != record["rule"]:
        override.pop("consecutive", None)  # don't inherit the default rule's N
    record.update(override)
    rule = str(record.get("rule", "limits_cusum_x2"))
    if rule in ("any_signal", "z2"):
        record["consecutive"] = 1
        return record
    if rule.startswith("limits_cusum_x") and explicit_consecutive is None:
        try:
            explicit_consecutive = int(rule.rsplit("x", 1)[1])
        except (ValueError, IndexError):
            explicit_consecutive = 1
    record["consecutive"] = int(explicit_consecutive or 1)
    return record


#: default tier for families with no configured pattern (design D5: unknown
#: families stay visible on the machine page)
TIER_SUPPORTING = "supporting"
_TIER_CACHE: dict = {}


def review_tier(name, config=None):
    """'sentinel' | 'supporting' | 'diagnostic' for a series/test name.

    Case-insensitive regexes under ``dashboard.review_tiers`` in scope.yaml
    (diagnostic checked first — an inflection-point series mentioning
    'position' must not sentinel-match on a substring). Unknown names are
    supporting so new families stay visible on the machine page.
    """
    if config is None:
        key = "_live"
        tiers = _TIER_CACHE.get(key)
        if tiers is None:
            cfg = load_dashboard_config()
            tiers = cfg.review_tiers or {}
            _TIER_CACHE[key] = tiers
    else:
        tiers = config.review_tiers or {}
    import re

    name = str(name or "")
    if re.search(str(tiers.get("diagnostic", "")), name, re.I):
        return "diagnostic"
    if re.search(str(tiers.get("sentinel", "")), name, re.I):
        return "sentinel"
    return TIER_SUPPORTING


def series_review_tier(series):
    """The review tier of a SpcSeries: its test name when raw, else the
    series name (derived series carry the family in their name)."""
    if series.test_id is not None and series.test is not None:
        return review_tier(series.test.name)
    return review_tier(series.name)


def dashboard_class_for(unit_type_name):
    """Slug of the dashboard class a UnitType belongs to (None → 'other')."""
    for cls in load_dashboard_config().classes:
        if unit_type_name in cls.unit_types:
            return cls.slug
    return None


def hidden_units_q(prefix=""):
    """A negated Q object excluding hidden units (name-prefix match).

    ``prefix`` adapts the join path to the model at hand ("" for SpcSeries,
    "series__" for SpcForecast / SpcPoint).
    """
    from django.db.models import Q

    excluded = Q()
    for unit_prefix in load_dashboard_config().hidden:
        excluded |= Q(**{f"{prefix}unit__name__istartswith": unit_prefix})
    return ~excluded


def metric_tier(metric_family, test_name=""):
    """'primary' | 'geometric' | 'secondary' for a series (first match wins).

    Patterns are fnmatch against the metric_family (falling back to the test
    name when the family is empty). Evaluation order follows the config's
    ``tiers:`` block (primary, explicit secondary, geometric) so per-leaf MLC
    detail stays secondary even though bank-level MLC is geometric; anything
    unmatched is secondary.
    """
    text = (metric_family or "").lower() or (test_name or "").lower()
    for tier in ("primary", "secondary", "geometric"):
        for pattern in load_dashboard_config().tiers.get(tier, []):
            if fnmatch.fnmatch(text, pattern.lower()):
                return tier
    return "secondary"


def tier_q(tier):
    """Q object matching a metric tier in SQL (metric_family OR test name)."""
    return patterns_q(load_dashboard_config().tiers.get(tier, []))


def patterns_q(patterns):
    """Q object matching ANY fnmatch pattern (metric_family OR test name)."""
    from django.db.models import Q

    regex = patterns_to_regex(patterns)
    return Q(metric_family__iregex=regex) | Q(test__name__iregex=regex)


def matrix_groups(class_slug):
    """Sentinel column groups for a class's landing matrix.

    scope.yaml lists plain columns [{label, patterns}] — wrapped as a single
    class-wide group — or entries carrying a ``columns`` key to split the
    class by modality (simulation: CT vs MRI), each optionally with its own
    ``unit_types`` (falling back to the class's).
    """
    raw = load_dashboard_config().matrix.get(class_slug, [])
    if not raw:
        return []
    if "columns" in raw[0]:
        return [
            {
                "unit_types": list(e.get("unit_types", [])) or None,
                "label": e.get("label", ""),
                "columns": [dict(c) for c in e.get("columns", [])],
            }
            for e in raw
        ]
    return [{"unit_types": None, "label": "", "columns": [dict(c) for c in raw]}]


def series_matches(series, patterns):
    """True when the series' metric_family (or test name) matches any pattern."""
    text = (series.metric_family or "").lower() or (series.test.name or "").lower()
    return any(fnmatch.fnmatch(text, p.lower()) for p in patterns)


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
