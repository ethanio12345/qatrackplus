"""SPC web views (design D4/D11; tasks 4.5, 6.0, 6.1, 6.1c).

* ``/spc/`` — series overview grouped by machine (task 6.0), gated to the
  ``qa.can_view_charts`` permission.
* ``/spc/series/<id>/`` — series chart with segments/limits/event markers,
  forecast band + crossing table, and "explain this step" deep links into
  the confirm dialog (task 6.1).
* ``/spc/events/<pk>/confirm/`` — the one-click confirmation dialog (4.5),
  gated to ``SPC_REVIEW_GROUPS``.

All SPC views set ``X-Frame-Options: SAMEORIGIN`` (task 6.1c) so a future
Homepage iframe tab stays possible without weakening the site-wide DENY.
"""

import csv
import datetime
import hashlib
import io
import re
import statistics
from collections import defaultdict

import numpy as np
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import (
    BooleanField,
    Case,
    Count,
    Exists,
    F,
    IntegerField,
    Max,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.clickjacking import xframe_options_sameorigin

from qatrack.qa import models as qa_models
from qatrack.spc import charting, models, scope
from qatrack.spc.engine import forecast as fc_engine
from qatrack.spc.reference import load_reference, reference_for
from qatrack.spc.scope import load_dashboard_config, series_review_tier
from qatrack.spc.services import events as events_service
from qatrack.spc.services import review_snapshot as review_snapshot_service
from qatrack.spc.services.catalog import catalog_rows, offset_band_candidates
from qatrack.spc.services.clinical import classify_acuity, clinical_statuses
from qatrack.spc.services.coverage import area_map
from qatrack.spc.services.inference import coincidence_scan, local_date
from qatrack.spc.services.lanes import lane_series_pks
from qatrack.spc.services.leaf_bank import leaf_units_map
from qatrack.spc.services.representative import (
    agreement,
    common_mode,
    representative_levels,
)
from qatrack.units import models as units_models

#: groups allowed to confirm/reject events when SPC_REVIEW_GROUPS is unset
DEFAULT_REVIEW_GROUPS = ("Physicist", "Admin")

TIER_FLOORS = {"daily": 10, "weekly": 6, "monthly": 5, "quarterly": 4}
OVERVIEW_PAGE_SIZE = 200


def review_group_names():
    return tuple(getattr(settings, "SPC_REVIEW_GROUPS", DEFAULT_REVIEW_GROUPS))


def user_is_reviewer(user):
    """Review gate: superusers and members of the review groups (by name,
    case-insensitively so 'physicists'/'Physicists' both work)."""
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    allowed = {name.lower() for name in review_group_names()}
    return any(group.name.lower() in allowed for group in user.groups.all())


def user_can_view_charts(user):
    """Chart-view gate (task 6.0): superusers and ``qa.can_view_charts``."""
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.has_perm("qa.can_view_charts")


def _overview_queryset(lane=None):
    """The annotated series registry behind the dashboard surfaces.

    One query: open-segment state, latest signal outcome, noise-changed
    existence, filtered count, latest affecting event and forecast state all
    arrive as annotations so an 8k-series registry renders in pages.
    Hidden units (scope.yaml ``dashboard.hidden_units`` — decommissioned and
    fixture machines) are excluded here: DASHBOARD surfaces only, the engine
    keeps tracking them. ``lane`` additionally scopes the registry to one
    presentation lane (``"clinical"`` on the dashboard surfaces so MPC series
    only appear on the MPC board — change spc-clinical-boards, task 2.2).
    """
    seg = models.SpcSegment.objects.filter(series=OuterRef("pk")).order_by(
        "-valid_from"
    )
    sig = models.SpcSignal.objects.filter(series=OuterRef("pk")).order_by(
        "-work_completed", "-id"
    )
    ev = models.SpcEvent.objects.filter(affected_series=OuterRef("pk")).order_by(
        "-date"
    )
    fcst = models.SpcForecast.objects.filter(series=OuterRef("pk")).order_by("-as_of")
    floor = Case(
        When(tier="daily", then=Value(10)),
        When(tier="weekly", then=Value(6)),
        When(tier="monthly", then=Value(5)),
        When(tier="quarterly", then=Value(4)),
        default=Value(10),
        output_field=IntegerField(),
    )
    qs = (
        models.SpcSeries.objects.filter(scope.hidden_units_q(), enabled=True)
        .select_related("unit", "test")
        .annotate(
            floor=floor,
            seg_centre=Subquery(seg.values("centre")[:1]),
            seg_sigma=Subquery(seg.values("sigma_mr")[:1]),
            seg_n=Subquery(seg.values("n_points")[:1]),
            seg_mode=Subquery(seg.values("status")[:1]),
            latest_status=Subquery(sig.values("status")[:1]),
            noise_changed=Exists(
                models.SpcSignal.objects.filter(
                    series=OuterRef("pk"), noise_changed=True
                )
            ),
            filtered_count=Count(
                "points", filter=Q(points__filtered=True), distinct=True
            ),
            last_event=Subquery(ev.values("date")[:1]),
            forecast_state=Subquery(fcst.values("state")[:1]),
        )
    )
    if lane:
        qs = qs.filter(pk__in=lane_series_pks(lane))
    return qs.annotate(
        settled=Case(
            When(seg_n__gte=F("floor"), then=True),
            default=False,
            output_field=BooleanField(),
        ),
        display_status=Case(
            When(
                Q(seg_n__isnull=True) | Q(seg_n__lt=F("floor")),
                then=Value("insufficient"),
            ),
            When(latest_status__isnull=True, then=Value("no_signal")),
            default=F("latest_status"),
        ),
    )


CLASS_ORDER = ("treatment", "simulation", "dosimetry", "other")

#: worst-first ranking of display_status for matrix cells. ``no_data`` =
#: zero ingested points ever (configured-but-never-performed tests) — kept
#: distinct from ``insufficient`` (re-baselined, re-accumulating).
_STATUS_RANK = {"no_data": 0, "insufficient": 1, "ok": 2, "warn": 3, "action": 4}

#: leading energy token in metric families: 6mv_…, 10fff_…, 9mev_…,
#: filter_9_300kv_… (DXR kV filters)
_ENERGY_PREFIX_RE = re.compile(
    r"^(filter_\d+_\d+kv|\d+mviec|\d+mv|\d+mev|\d+fff)(?=_|$)"
)


def _energy_key(series):
    """Energy bucket for a series ('6MV', '10FFF', '300 kV f9', …).

    MPC series carry ``series.energy`` (e.g. '6x'); daily-constancy and
    monthly families encode the energy as the metric_family prefix.
    Unparseable -> 'other'.
    """
    if series.energy:
        key = series.energy.lower()
    else:
        match = _ENERGY_PREFIX_RE.match((series.metric_family or "").lower())
        if match is None:
            return "other"
        key = match.group(1)
    filter_match = re.match(r"filter_(\d+)_(\d+)kv$", key)
    if filter_match:
        return f"{filter_match.group(2)} kV f{filter_match.group(1)}"
    return key.upper().replace("MVIEC", "MV").replace("MEV", "MeV")


def _series_class(series):
    return scope.dashboard_class_for(series.unit.type.name) or "other"


def _group_rows_by_class(rows):
    """Ordered [(slug, label, rows)] with empty groups dropped."""
    grouped = {slug: [] for slug in CLASS_ORDER}
    labels = {slug: slug.title() for slug in CLASS_ORDER}
    for cls in load_dashboard_config().classes:
        labels[cls.slug] = cls.label
    for row in rows:
        grouped[_series_class(row)].append(row)
    return [
        (slug, labels[slug], grouped[slug]) for slug in CLASS_ORDER if grouped[slug]
    ]


def _matrix_data(class_slug="treatment", lane=None):
    """Machine × sentinel matrix groups for the landing page, with
    per-energy breakdowns inside every cell.

    Returns [{label, columns, machines}] — a class may split into modality
    groups (simulation: CT vs MRI), each with its own columns and machines;
    ``machines`` = [{pk, name, cells}] aligned to the group's column order.
    Each cell {label, status, red_amber, n, energies} carries the worst
    status across the machine's series matching that sentinel plus the
    per-energy statuses so each beam's first alert is visible (6X vs 10X vs
    10FFF…). Series with zero ingested points read ``no_data`` — configured
    but never performed — not ``insufficient``. Only machines with at least
    one sentinel-matching series appear.
    """
    cls = next(
        (c for c in load_dashboard_config().classes if c.slug == class_slug), None
    )
    groups_cfg = scope.matrix_groups(class_slug)
    if cls is None or not groups_cfg:
        return []
    groups = []
    for gcfg in groups_cfg:
        cols = gcfg["columns"]
        unit_types = gcfg["unit_types"] or cls.unit_types
        union_q = Q()
        for col in cols:
            union_q |= scope.patterns_q(col["patterns"])
        rows = list(
            _overview_queryset(lane=lane)
            .filter(unit__type__name__in=unit_types)
            .filter(union_q)
            .annotate(npts=Count("points"))
            .order_by("unit__name", "name")
        )
        machines = {}
        for row in rows:
            machine = machines.setdefault(
                row.unit.pk,
                {
                    "pk": row.unit.pk,
                    "name": row.unit.name,
                    "cells": [
                        {
                            "label": col["label"],
                            "status": "no_data",
                            "red_amber": False,
                            "n": 0,
                            "energies": {},
                        }
                        for col in cols
                    ],
                },
            )
            for cell, col in zip(machine["cells"], cols):
                if not scope.series_matches(row, col["patterns"]):
                    continue
                energy = _energy_key(row)
                bucket = cell["energies"].setdefault(
                    energy,
                    {"key": energy, "status": "no_data", "red_amber": False, "n": 0},
                )
                bucket["n"] += 1
                if row.npts == 0:
                    status = "no_data"  # configured, never performed
                elif row.display_status == "no_signal":
                    status = "ok"  # "no signal yet" is healthy on the sentinel board
                else:
                    status = row.display_status
                if _STATUS_RANK.get(status, 0) > _STATUS_RANK.get(bucket["status"], 0):
                    bucket["status"] = status
                if row.forecast_state in ("red", "amber"):
                    bucket["red_amber"] = True
        for machine in machines.values():
            for cell in machine["cells"]:
                buckets = list(cell["energies"].values())
                cell["n"] = sum(b["n"] for b in buckets)
                if buckets:
                    worst = max(buckets, key=lambda b: _STATUS_RANK.get(b["status"], 0))
                    cell["status"] = worst["status"]
                    cell["red_amber"] = any(b["red_amber"] for b in buckets)
                cell["energies"] = sorted(buckets, key=lambda b: b["key"])
        groups.append(
            {
                "label": gcfg["label"],
                "columns": cols,
                "machines": sorted(machines.values(), key=lambda m: m["name"].lower()),
            }
        )
    return groups


#: clinical state rank (worst first) for machine-level board aggregation
CLINICAL_RANK = {
    "red": 0,
    "amber": 1,
    "green": 2,
    "not_applicable": 3,
    "no_data": 4,
}


def _clinical_rows(series_rows):
    """Attach the derived ClinicalStatus to each annotated series row."""
    statuses = clinical_statuses(list(series_rows))
    for row in series_rows:
        st = statuses.get(row.pk)
        row.clinical = st.state if st else "no_data"
        row.clinical_source = st.source if st else ""
        row.clinical_duration = st.duration_sessions if st else 0
        row.clinical_as_of = st.as_of if st else None
        row.clinical_flags = st.flags_90d if st else 0
        row.clinical_stale = st.stale if st else False
        # triage-recalibration: review tier + acuity gate the headline
        row.review_tier = series_review_tier(row)
        row.acuity = classify_acuity(st, row.forecast_state) if st else None
    return statuses


#: display tier rank: sentinels first, then supporting; diagnostic last —
#: machine-level state is the worst ACUTE state over sentinel series, with
#: supporting as the fallback when a machine tracks no sentinel (design D5)
_TIER_RANK = {"sentinel": 0, "supporting": 1, "diagnostic": 2}


def _machine_board(series_rows, statuses):
    """Machine-level clinical board rows: worst clinical state across the
    machine's sentinel-tier series (triage-recalibration: a diagnostic amber
    can no longer amber a machine), with the worst series' evidence."""
    machines = {}
    for row in series_rows:
        slot = machines.setdefault(
            row.unit_id,
            {"unit_pk": row.unit_id, "unit_name": row.unit.name, "series": []},
        )
        slot["series"].append(row)
    board = []
    for slot in machines.values():
        rows = slot["series"]
        sentinel_rows = [r for r in rows if r.review_tier == "sentinel"]
        pool = (
            sentinel_rows or [r for r in rows if r.review_tier == "supporting"] or rows
        )
        ranked = sorted(
            pool,
            key=lambda r: (
                CLINICAL_RANK.get(r.clinical, 9),
                -(1 if r.acuity == "acute" else 0),
            ),
        )
        worst = ranked[0]
        board.append(
            {
                "unit_pk": slot["unit_pk"],
                "unit_name": slot["unit_name"],
                "state": worst.clinical,
                "source": worst.clinical_source,
                "duration": worst.clinical_duration,
                "as_of": worst.clinical_as_of,
                "flags": worst.clinical_flags,
                "stale": worst.clinical_stale,
                "worst_series": worst.name,
                "worst_series_pk": worst.pk,
                "n_red": sum(1 for r in rows if r.clinical == "red"),
                "n_amber": sum(1 for r in rows if r.clinical == "amber"),
                "n_not_applicable": sum(
                    1 for r in rows if r.clinical == "not_applicable"
                ),
                "n_stale": sum(1 for r in rows if r.clinical_stale),
                "n_chronic": sum(1 for r in rows if r.acuity == "chronic"),
                "tier_source": worst.review_tier,
            }
        )
    board.sort(key=lambda m: (CLINICAL_RANK.get(m["state"], 9), m["unit_name"]))
    return board


#: per-surface context caches (task 2.13 measurement + the caching
#: directive): every assembled page payload goes through the shared cache
#: with the enabled-series count bound into the entry so a registry sync
#: invalidates it mid-TTL; ``?fresh=1`` forces a rebuild everywhere. TTLs
#: reflect how fresh a physicist expects each surface to be.
DASHBOARD_CACHE_KEY = "spc_dashboard_context"
DASHBOARD_CACHE_TTL = 60 * 10
MPC_CACHE_KEY = "spc_mpc_context"
MPC_CACHE_TTL = 60 * 10
REVIEW_CACHE_KEY = "spc_review_context"
REVIEW_CACHE_TTL = 60 * 10
UNIT_BOARD_CACHE_KEY = "spc_unit_board_context"
UNIT_BOARD_CACHE_TTL = 60 * 10
LOOKUP_CACHE_KEY = "spc_lookup_results"
LOOKUP_CACHE_TTL = 60 * 10


STRIP_CACHE_KEY = "spc_status_strip"
STRIP_CACHE_TTL = 60 * 10
WALL_CACHE_KEY = "spc_status_wall"
GOVERNANCE_CACHE_KEY = "spc_governance"
GOVERNANCE_CACHE_TTL = 60 * 60


def _sentinel_rows():
    """The clinical lane's sentinel-tier series rows (triage-recalibration
    D5) — the beam-performance set the headline surfaces are built from."""
    rows = list(_overview_queryset(lane="clinical"))
    return [r for r in rows if series_review_tier(r) == "sentinel"]


def status_strip_context():
    """The homepage status strip's data (D6: rides the existing habit).

    Level-1 glance: sentinel-tier series only — acute clinical items first,
    then the quiet-machine count. Cached 10 min with count validation.
    """
    total = models.SpcSeries.objects.filter(enabled=True).count()
    cached = cache.get(STRIP_CACHE_KEY)
    if cached is not None and cached[0] == total:
        return cached[1]

    sentinel = _sentinel_rows()
    statuses = clinical_statuses(sentinel)
    flagged = []
    n_red = n_amber = 0
    for row in sentinel:
        st = statuses.get(row.pk)
        if st is None or st.state not in ("red", "amber"):
            continue
        acuity = classify_acuity(st, row.forecast_state) or "acute"
        item = {
            "unit_name": row.unit.name,
            "series": row.name,
            "series_pk": row.pk,
            "state": st.state,
            "acute": acuity == "acute",
            "duration": st.duration_sessions,
            "forecast_state": row.forecast_state,
        }
        if st.state == "red":
            n_red += 1
        else:
            n_amber += 1
        if acuity == "acute":
            flagged.append(item)
    machines = {row.unit_id for row in sentinel}
    context = {
        "n_machines": len(machines),
        "n_quiet": len(
            machines
            - {
                row.unit_id
                for row in sentinel
                if statuses.get(row.pk)
                and statuses.get(row.pk).state in ("red", "amber")
            }
        ),
        "flagged": flagged,
        "n_red": n_red,
        "n_amber": n_amber,
        "n_trend_alerts": sum(
            1 for row in sentinel if row.forecast_state in ("red", "amber")
        ),
    }
    cache.set(STRIP_CACHE_KEY, (total, context), STRIP_CACHE_TTL)
    return context


@login_required
@xframe_options_sameorigin
def dashboard(request):
    """SPC landing page: one card per equipment class — treatment /
    simulation / dosimetry — with the numbers that matter, plus a
    machine × sentinel matrix per class (modality-split where configured)
    that surfaces the drift indicators first. The assembled context is
    cached for 10 minutes (``?fresh=1`` forces a rebuild)."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    total = models.SpcSeries.objects.filter(enabled=True).count()
    cached = None if request.GET.get("fresh") else cache.get(DASHBOARD_CACHE_KEY)
    if cached is not None and cached[0] == total:
        return render(request, "spc/dashboard.html", cached[1])

    classes = load_dashboard_config().classes
    cards = []
    boards = []
    candidates_qs = models.SpcEvent.objects.filter(
        status=models.SpcEvent.STATUS_CANDIDATE,
        source=models.SpcEvent.SOURCE_INFERRED,
    )
    for cls in classes:
        qs = _overview_queryset(lane="clinical").filter(
            unit__type__name__in=cls.unit_types
        )
        agg = qs.aggregate(
            n_series=Count("id"),
            n_units=Count("unit", distinct=True),
            action=Count("id", filter=Q(latest_status="action")),
            warn=Count("id", filter=Q(latest_status="warn")),
            red_amber=Count("id", filter=Q(forecast_state__in=("red", "amber"))),
            noise=Count("id", filter=Q(noise_changed=True)),
        )
        rows = list(qs)
        statuses = _clinical_rows(rows)
        cards.append(
            {
                "slug": cls.slug,
                "label": cls.label,
                "n_units": agg["n_units"],
                "n_series": agg["n_series"],
                "action": agg["action"],
                "warn": agg["warn"],
                "red_amber": agg["red_amber"],
                "noise": agg["noise"],
                "candidates": candidates_qs.filter(
                    unit__type__name__in=cls.unit_types
                ).count(),
                "n_clinical_red": sum(1 for r in rows if r.clinical == "red"),
                "n_clinical_amber": sum(1 for r in rows if r.clinical == "amber"),
                "n_clinical_green": sum(1 for r in rows if r.clinical == "green"),
                "n_clinical_na": sum(1 for r in rows if r.clinical == "not_applicable"),
            }
        )
        if rows:
            boards.append(
                {
                    "slug": cls.slug,
                    "label": cls.label,
                    "machines": _machine_board(rows, statuses),
                }
            )
    matrices = []
    for cls in classes:
        groups = _matrix_data(cls.slug, lane="clinical")
        if groups:
            matrices.append({"slug": cls.slug, "label": cls.label, "groups": groups})
    context = {"cards": cards, "matrices": matrices, "boards": boards}
    cache.set(DASHBOARD_CACHE_KEY, (total, context), DASHBOARD_CACHE_TTL)
    return render(request, "spc/dashboard.html", context)


@login_required
@xframe_options_sameorigin
def class_table(request, slug="all"):
    """Series table scoped to one equipment class (treatment / simulation /
    dosimetry, or ``all``): grouped by machine, filterable, paginated, and
    split into metric-prominence tiers — primary drift sentinels (output,
    flatness, symmetry, energy) first, geometric next, the rest secondary."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    classes = load_dashboard_config().classes
    cls = next((c for c in classes if c.slug == slug), None)
    if slug != "all" and cls is None:
        raise Http404("Unknown equipment class.")

    series_qs = _overview_queryset(lane="clinical")
    if cls is not None:
        series_qs = series_qs.filter(unit__type__name__in=cls.unit_types)
    unit = request.GET.get("unit") or ""
    tier = request.GET.get("tier") or ""
    status = request.GET.get("status") or ""
    group = request.GET.get("group") or "all"

    # metric-prominence tiers (primary wins over geometric; secondary is the
    # explicit list plus everything unmatched). Default view = ALL so nothing
    # disappears; the pills narrow to the drift sentinels.
    tier_qs = {
        "primary": scope.tier_q("primary"),
        "geometric": scope.tier_q("geometric") & ~scope.tier_q("primary"),
        "secondary": ~scope.tier_q("primary") & ~scope.tier_q("geometric"),
    }
    if group not in tier_qs:
        group = "all"
    else:
        series_qs = series_qs.filter(tier_qs[group])
    tier_counts = {
        "primary": series_qs.filter(tier_qs["primary"]).count(),
        "geometric": series_qs.filter(tier_qs["geometric"]).count(),
        "secondary": series_qs.filter(tier_qs["secondary"]).count(),
    }
    if unit:
        series_qs = series_qs.filter(unit__pk=unit)
    if tier:
        series_qs = series_qs.filter(tier=tier)
    if status:
        series_qs = series_qs.filter(display_status=status)

    paginator = Paginator(series_qs.order_by("unit__name", "name"), OVERVIEW_PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page"))
    _clinical_rows(page.object_list)

    context = {
        "page_obj": page,
        "units": models.SpcSeries.objects.filter(scope.hidden_units_q(), enabled=True)
        .filter(**({"unit__type__name__in": cls.unit_types} if cls else {}))
        .values_list("unit__pk", "unit__name")
        .distinct()
        .order_by("unit__name"),
        "tiers": models.SpcSeries.TIERS,
        "status_choices": [
            ("ok", "ok"),
            ("warn", "warn"),
            ("action", "action"),
            ("insufficient", "insufficient"),
            ("no_signal", "no signal"),
        ],
        "unit": unit,
        "tier": tier,
        "status": status,
        "group": group,
        "tier_counts": tier_counts,
        "class_slug": slug,
        "class_label": cls.label if cls else "All equipment",
        "class_tabs": [(c.slug, c.label) for c in classes] + [("all", "All")],
    }
    return render(request, "spc/overview.html", context)


def _forecast_band(series, last_date, row):
    """(dates, lo, median, hi) from the selected model, or None."""
    if row is None or not row.selection or not row.selection.get("method"):
        return None
    segment = series.segments.order_by("-valid_from").first()
    if segment is None:
        return None
    values = [
        v
        for v in segment.points.filter(filtered=False)
        .order_by("work_completed")
        .values_list("value_clean", flat=True)
        if v is not None
    ]
    try:
        candidate = fc_engine.refit_by_name(values, row.selection["method"])
        if candidate is None:
            return None
        paths = candidate.simulate(
            steps=30, n_paths=200, rng=np.random.default_rng(row.seed or 0)
        )
        dates = fc_engine.working_day_dates(last_date, 30)
        lo = np.quantile(paths, 0.1, axis=0)
        hi = np.quantile(paths, 0.9, axis=0)
        med = np.quantile(paths, 0.5, axis=0)
        return (dates, lo, med, hi)
    except Exception:  # noqa: BLE001 — a band must never break the page
        return None


@login_required
@xframe_options_sameorigin
def unit_board(request, pk):
    """Unit representative-output board (task 2.7, design D4).

    Per-energy × instrument rows from the stored EWMA chain (level,
    expected today, innovation, verdict), the unit common mode across the
    clinical instruments, and the array-vs-MPC same-day agreement row when
    the unit runs MPC beam checks. Computed per request — the D4 measured
    budget is ≈ 70 live series × 60 points.
    """
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")
    unit = get_object_or_404(units_models.Unit, pk=pk)

    series = list(
        models.SpcSeries.objects.filter(unit=unit, enabled=True).select_related(
            "unit", "test"
        )
    )
    total = models.SpcSeries.objects.filter(enabled=True).count()
    key = (
        f"{UNIT_BOARD_CACHE_KEY}:{unit.pk}:"
        f"{slugify(unit.name or f'unit-{unit.pk}')}"
    )
    cached = None if request.GET.get("fresh") else cache.get(key)
    if cached is not None and cached[0] == total:
        return render(request, "spc/unit_board.html", cached[1])

    mpc_pks = set(lane_series_pks("mpc"))
    clinical = [s for s in series if s.pk not in mpc_pks]
    mpc = [s for s in series if s.pk in mpc_pks]

    levels = representative_levels(series)
    rows = sorted(levels.values(), key=lambda lv: (lv.energy or "", lv.instrument))
    clinical_levels = [levels[s.pk] for s in clinical]
    mpc_levels = [levels[s.pk] for s in mpc]
    common = common_mode(clinical_levels)
    agreement_row = agreement(clinical_levels, mpc_levels)

    context = {
        "unit": unit,
        "rows": rows,
        "common": common,
        "agreement": agreement_row,
        "n_mpc": len(mpc),
        "n_clinical": len(clinical),
    }
    cache.set(key, (total, context), UNIT_BOARD_CACHE_TTL)
    return render(request, "spc/unit_board.html", context)


@login_required
@xframe_options_sameorigin
def mpc_board(request):
    """MPC beam-check board (task 3.1): the MPC-lane scope grouped by
    machine and energy with the engine's full capability — statistical
    state, trend alert, segment centre, point count, last reading — and
    chart links carrying Varian machine-threshold reference lines (labelled
    as machine thresholds, never as clinical limits). Per-leaf MLC series
    are derived series; the bank view (task 3.2) owns them, so the board
    stays a short table instead of hundreds of rows."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    total = models.SpcSeries.objects.filter(enabled=True).count()
    cached = None if request.GET.get("fresh") else cache.get(MPC_CACHE_KEY)
    if cached is not None and cached[0] == total:
        return render(request, "spc/mpc.html", cached[1])

    rows = list(
        _overview_queryset(lane="mpc")
        .exclude(derived_kind=models.SpcSeries.KIND_BANK_RESIDUAL)
        .exclude(derived_kind=models.SpcSeries.KIND_DEVIATION)
        .annotate(last_point=Max("points__work_completed"))
        .order_by("unit__name", "energy", "name")
    )
    leaf_units = leaf_units_map()
    machines = defaultdict(lambda: defaultdict(list))
    for row in rows:
        energy = (row.energy or "").strip().upper() or "—"
        machines[row.unit.name][energy].append(row)
    machine_groups = [
        {
            "name": name,
            "energies": [
                {"energy": energy, "series": series}
                for energy, series in sorted(energies.items())
            ],
            "leaf_unit_pk": next(
                (pk for pk, unit_name in leaf_units.items() if unit_name == name),
                None,
            ),
        }
        for name, energies in sorted(machines.items())
    ]
    context = {"machines": machine_groups, "n_series": len(rows)}
    cache.set(MPC_CACHE_KEY, (total, context), MPC_CACHE_TTL)
    return render(request, "spc/mpc.html", context)


@login_required
@xframe_options_sameorigin
def leaf_bank(request, pk):
    """MLC leaf bank heat map (task 3.2, design D11): bank × position cells
    of the latest stored residual per derived leaf series, ranked so a
    standout leaf is findable, with drill-down to each leaf's series chart.
    On-the-fly aggregation — the D11 measured query is ~39 ms for 360
    leaves; a perf test guards the render."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")
    unit = get_object_or_404(units_models.Unit, pk=pk)

    total = models.SpcSeries.objects.filter(enabled=True).count()
    key = f"{UNIT_BOARD_CACHE_KEY}:leafbank:{unit.pk}:{slugify(unit.name or f'unit-{unit.pk}')}"
    cached = None if request.GET.get("fresh") else cache.get(key)
    if cached is not None and cached[0] == total:
        bank_map = cached[1]
    else:
        from qatrack.spc.services.leaf_bank import leaf_bank_data

        bank_map = leaf_bank_data(unit)
        cache.set(key, (total, bank_map), UNIT_BOARD_CACHE_TTL)

    from qatrack.spc.services.leaf_bank import stale_leaf_count

    rows = []
    for position in bank_map.positions:
        row_cells = [
            {"bank": bank, "cell": bank_map.cells.get((bank, position))}
            for bank in bank_map.banks
        ]
        rows.append({"position": position, "cells": row_cells})

    context = {
        "unit": unit,
        "bank_map": bank_map,
        "banks": bank_map.banks,
        "rows": rows,
        "stale_count": stale_leaf_count(bank_map),
    }
    return render(request, "spc/leaf_bank.html", context)


def _sparkline_svg(values, width=220, height=36):
    """A minimal inline sparkline (last values, normalised) — no chart
    library, so the wall page stays a handful of kilobytes per machine."""
    if not values:
        return ""
    vals = [v for v in values if v is not None][-30:]
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    step = width / (len(vals) - 1)
    pts = " ".join(
        f"{i * step:.1f},{height - 2 - (v - lo) / span * (height - 4):.1f}"
        for i, v in enumerate(vals)
    )
    return (
        f'<svg width="{width}" height="{height}" aria-hidden="true">'
        f'<polyline points="{pts}" fill="none" stroke="#e67e22" '
        f'stroke-width="1.5"/></svg>'
    )


@login_required
@xframe_options_sameorigin
def status_wall(request):
    """The always-on beam-status wall page (spc-triage-recalibration 4.2):
    one dark row per machine — sentinel sparklines, engine state dots,
    trend alerts, as-of/staleness. Sentinel tier only; cached 10 min."""
    print("DEBUG wall request:", type(request))
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    total = models.SpcSeries.objects.filter(enabled=True).count()
    cached = None if request.GET.get("fresh") else cache.get(WALL_CACHE_KEY)
    if cached is not None and cached[0] == total:
        return render(request, "spc/status_wall.html", cached[1])

    sentinel = _sentinel_rows()
    statuses = clinical_statuses(sentinel)
    values_by_series = defaultdict(list)
    for sid, value in (
        models.SpcPoint.objects.filter(
            series_id__in=[r.pk for r in sentinel], filtered=False
        )
        .order_by("work_completed")
        .values_list("series_id", "value_clean")
    ):
        values_by_series[sid].append(value)

    machines = defaultdict(list)
    for row in sentinel:
        st = statuses.get(row.pk)
        machines[row.unit.name].append(
            {
                "name": row.name,
                "pk": row.pk,
                "energy": row.energy,
                "state": st.state if st else "no_data",
                "stale": st.stale if st else False,
                "as_of": st.as_of if st else None,
                "forecast_state": row.forecast_state,
                "sparkline": _sparkline_svg(values_by_series.get(row.pk, [])),
                "latest": values_by_series.get(row.pk, [None])[-1],
            }
        )
    context = {
        "machines": [
            {"name": name, "series": rows} for name, rows in sorted(machines.items())
        ],
        "generated": timezone.now(),
    }
    cache.set(WALL_CACHE_KEY, (total, context), STRIP_CACHE_TTL)
    return render(request, "spc/status_wall.html", context)


@login_required
@xframe_options_sameorigin
def governance(request):
    """The monthly governance page (spc-triage-recalibration 4.3, the El
    Mouden pattern): aggregates only — completion, pass rates, unreviewed
    sessions, service events, sentinel trend counts, band-problem queue.
    Cached 1 hour."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    cached = cache.get(GOVERNANCE_CACHE_KEY)
    if cached is not None:
        return render(request, "spc/governance.html", cached)

    month_ago = timezone.now() - datetime.timedelta(days=30)
    verdict_counts = dict(
        qa_models.TestInstance.objects.filter(
            work_completed__gte=month_ago, pass_fail__isnull=False
        )
        .exclude(pass_fail="")
        .values_list("pass_fail")
        .annotate(n=Count("id"))
    )
    sessions_30d = qa_models.TestListInstance.objects.filter(
        work_completed__gte=month_ago
    ).count()
    unreviewed = qa_models.TestListInstance.objects.filter(
        all_reviewed=False, in_progress=False
    ).count()
    try:
        from qatrack.service_log import models as sl_models

        service_events_30d = sl_models.ServiceEvent.objects.filter(
            date_time__gte=month_ago
        ).count()
    except Exception:
        service_events_30d = None
    sentinel = _sentinel_rows()
    trend_alerts = sum(1 for r in sentinel if r.forecast_state in ("red", "amber"))
    band_queue = len(offset_band_candidates())

    context = {
        "sessions_30d": sessions_30d,
        "unreviewed": unreviewed,
        "verdict_counts": verdict_counts,
        "n_ok": verdict_counts.get(qa_models.OK, 0),
        "n_tol": verdict_counts.get(qa_models.TOLERANCE, 0),
        "n_action": verdict_counts.get(qa_models.ACTION, 0),
        "service_events_30d": service_events_30d,
        "trend_alerts": trend_alerts,
        "band_queue": band_queue,
        "generated": timezone.now(),
    }
    cache.set(GOVERNANCE_CACHE_KEY, context, GOVERNANCE_CACHE_TTL)
    return render(request, "spc/governance.html", context)


def lookup(request):
    """Series lookup (task 2.11): find any tracked series — including
    retired lists, hidden units and lanes outside the dashboard defaults —
    by unit, name, scope area, tier or activity period; open its chart;
    export the underlying readings as CSV. No dashboard hiding applies:
    this is the completeness surface, so only ``enabled`` filters.
    """
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    unit = request.GET.get("unit") or ""
    name = (request.GET.get("name") or "").strip()
    area = request.GET.get("area") or ""
    tier = request.GET.get("tier") or ""
    date_from = request.GET.get("from") or ""
    date_to = request.GET.get("to") or ""

    # the results payload (rows + truncation flag + area choices) is cached
    # against the enabled-series total — a registry sync invalidates it
    # mid-TTL and ``?fresh=1`` forces a rebuild
    total = models.SpcSeries.objects.filter(enabled=True).count()
    params = f"{unit}|{name}|{area}|{tier}|{date_from}|{date_to}"
    key = f"{LOOKUP_CACHE_KEY}:{hashlib.sha1(params.encode()).hexdigest()}"
    cached = None if request.GET.get("fresh") else cache.get(key)
    if cached is not None and cached[0] == total:
        results, truncated, areas = cached[1], cached[2], cached[3]
    else:
        qs = models.SpcSeries.objects.filter(enabled=True).select_related(
            "unit", "test"
        )
        if unit:
            qs = qs.filter(unit__pk=unit)
        if name:
            qs = qs.filter(name__icontains=name)
        if tier:
            qs = qs.filter(tier=tier)

        slug_areas = area_map()
        rows = list(
            qs.annotate(last_point=Max("points__work_completed")).order_by(
                "unit__name", "name"
            )[:500]
        )
        results = []
        for row in rows:
            row_area = slug_areas.get(row.slug, "unassigned")
            if area and row_area != area:
                continue
            if date_from or date_to:
                if row.last_point is None:
                    continue
                last = timezone.localdate(row.last_point)
                if date_from and last < _parse_date(date_from):
                    continue
                if date_to and last > _parse_date(date_to):
                    continue
            results.append(
                {
                    "pk": row.pk,
                    "unit": row.unit.name,
                    "name": row.name,
                    "tier": row.tier,
                    "area": row_area,
                    "last_point": row.last_point,
                }
            )
        truncated = len(results) >= 500
        areas = sorted({*slug_areas.values(), "unassigned"})
        cache.set(key, (total, results, truncated, areas), LOOKUP_CACHE_TTL)

    context = {
        "results": results,
        "units": models.SpcSeries.objects.filter(enabled=True)
        .values_list("unit__pk", "unit__name")
        .distinct()
        .order_by("unit__name"),
        "areas": areas,
        "tiers": models.SpcSeries.TIERS,
        "unit": unit,
        "name": name,
        "area": area,
        "tier": tier,
        "date_from": date_from,
        "date_to": date_to,
        "truncated": truncated,
    }
    return render(request, "spc/lookup.html", context)


def _parse_date(value):
    from django.utils.dateparse import parse_date as dj_parse_date

    parsed = dj_parse_date(value)
    return (
        timezone.make_aware(datetime.datetime.combine(parsed, datetime.time.min)).date()
        if parsed
        else None
    )


@login_required
@xframe_options_sameorigin
def lookup_csv(request, pk):
    """CSV of a series' readings within ``?from``/``?to`` (full history by
    default) — the lookup page's export (task 2.11, spec scenario)."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")
    series = get_object_or_404(models.SpcSeries, pk=pk)

    points = series.points.order_by("work_completed", "id")
    date_from = _parse_date(request.GET.get("from") or "")
    date_to = _parse_date(request.GET.get("to") or "")
    if date_from:
        points = points.filter(
            work_completed__gte=timezone.make_aware(
                datetime.datetime.combine(date_from, datetime.time.min)
            )
        )
    if date_to:
        points = points.filter(
            work_completed__lte=timezone.make_aware(
                datetime.datetime.combine(date_to, datetime.time.max)
            )
        )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "series_pk",
            "unit",
            "series",
            "work_completed",
            "value_raw",
            "value_clean",
            "filtered",
            "filter_reason",
            "signal_status",
        ]
    )
    signals = {
        s.point_id: s.status for s in series.signals.all().only("point_id", "status")
    }
    for point in points:
        writer.writerow(
            [
                series.pk,
                series.unit.name,
                series.name,
                point.work_completed.isoformat(),
                point.value_raw,
                point.value_clean,
                point.filtered,
                point.filter_reason,
                signals.get(point.pk, ""),
            ]
        )
    stamp = timezone.localdate().isoformat()
    response = HttpResponse(buffer.getvalue(), content_type="text/csv")
    response["Content-Disposition"] = (
        f'attachment; filename="spc_series_{series.pk}_{stamp}.csv"'
    )
    return response


@login_required
@xframe_options_sameorigin
def series_chart(request, pk):
    """Series chart + crossings + "explain this step" deep links (6.1)."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    series = get_object_or_404(models.SpcSeries, pk=pk)
    events = list(
        models.SpcEvent.objects.filter(
            affected_series=series, status=models.SpcEvent.STATUS_CONFIRMED
        )
        .order_by("date")
        .values_list("date", flat=True)[:12]
    )
    event_dates = [
        timezone.make_aware(datetime.datetime.combine(d, datetime.time.min))
        for d in events
    ]

    forecast_row = series.forecasts.order_by("-as_of").first()
    last_date = (
        series.points.order_by("-work_completed")
        .values_list("work_completed", flat=True)
        .first()
    )
    band = (
        _forecast_band(
            series,
            last_date.date() if last_date else timezone.localdate(),
            forecast_row,
        )
        if last_date
        else None
    )
    # the rendered PNG is deterministic in (stored data, params): key on the
    # newest point, segment tail, confirmed events and forecast as-of so any
    # engine change re-renders; params ride in the key (task 2.8/3.1
    # overlays) — a repeat chart view costs a cache hit instead of a render
    newest_point = series.points.order_by("-id").values_list("id", flat=True).first()
    seg_tail = series.segments.order_by("-pk").values_list("pk", "id").first()
    event_tail = models.SpcEvent.objects.filter(
        affected_series=series, status=models.SpcEvent.STATUS_CONFIRMED
    ).aggregate(n=Count("id"), top=Max("id"))
    chart_key = (
        f"spc_chart_uri:{series.pk}:{newest_point}:{seg_tail[0] if seg_tail else 0}:"
        f"{event_tail['n']}:{event_tail['top']}:"
        f"{forecast_row.as_of.isoformat() if forecast_row else 'none'}:"
        f"o={request.GET.get('overlay', '')};t={request.GET.get('thresholds', '')};"
        f"m={request.GET.get('machine_thresholds', '')}"
    )
    png_uri = cache.get(chart_key)
    if png_uri is None:
        png_uri = charting.png_data_uri(
            charting.series_chart_png(
                series,
                events=event_dates,
                band=band,
                overlay=_overlay_rows(series, request),
                thresholds=_threshold_lines(series, request),
            )
        )
        cache.set(chart_key, png_uri, 60 * 60 * 12)

    candidates = list(
        models.SpcEvent.objects.filter(
            affected_series=series, status=models.SpcEvent.STATUS_CANDIDATE
        ).order_by("-date")[:8]
    )
    crossings = (forecast_row.levels or {}) if forecast_row else {}
    overlay_pk = request.GET.get("overlay") or ""
    overlay_series = None
    if overlay_pk:
        candidate = (
            models.SpcSeries.objects.filter(pk=overlay_pk, enabled=True)
            .select_related("unit")
            .first()
        )
        if candidate is not None and candidate.pk != series.pk:
            overlay_series = candidate

    context = {
        "series": series,
        "png_uri": png_uri,
        "forecast": forecast_row,
        "crossings": crossings,
        "candidates": candidates,
        "metric_tier": scope.metric_tier(series.metric_family, series.test.name),
        "overlay_series": overlay_series,
        "show_thresholds": bool(request.GET.get("thresholds")),
        "machine_thresholds": bool(request.GET.get("machine_thresholds")),
        "companion_series": _companion_series(series),
    }
    return render(request, "spc/series_chart.html", context)


def _threshold_lines(series, request):
    """Reference lines for the series chart (tasks 2.8 / 3.1).

    ``?thresholds=1`` draws the (unit, test) UTI band as labelled myQA
    tolerance/action lines. ``?machine_thresholds=1`` draws the SAME stored
    band but labels it a machine threshold — the MPC board's vendor limits
    must never read as clinical action limits (spc-mpc-board spec).
    """
    myqa = request.GET.get("thresholds")
    machine = request.GET.get("machine_thresholds")
    if not myqa and not machine:
        return []
    if series.test_id is None:
        return []
    uti = (
        qa_models.UnitTestInfo.objects.filter(unit=series.unit, test=series.test)
        .select_related("tolerance")
        .first()
    )
    tol = uti.tolerance if uti else None
    if tol is None:
        return []
    if machine:
        specs = (
            ("act_low", "machine threshold ↓", "#7f7f7f"),
            ("tol_low", "machine threshold ↓", "#7f7f7f"),
            ("tol_high", "machine threshold ↑", "#7f7f7f"),
            ("act_high", "machine threshold ↑", "#7f7f7f"),
        )
    else:
        specs = (
            ("act_low", "action ↓", "#d62728"),
            ("tol_low", "tolerance ↓", "#9467bd"),
            ("tol_high", "tolerance ↑", "#9467bd"),
            ("act_high", "action ↑", "#d62728"),
        )
    lines = []
    for attr, label, color in specs:
        value = getattr(tol, attr, None)
        if value is not None:
            lines.append(
                {"label": f"{label} {value}", "y": float(value), "color": color}
            )
    return lines


def _overlay_rows(series, request):
    """The correlated second series' clean rows when ``?overlay=<pk>`` (2.8)."""
    overlay_pk = request.GET.get("overlay") or ""
    if not overlay_pk or overlay_pk == str(series.pk):
        return None
    candidate = (
        models.SpcSeries.objects.filter(pk=overlay_pk, enabled=True)
        .select_related("unit")
        .first()
    )
    if candidate is None:
        return None
    rows = list(
        candidate.points.filter(filtered=False, value_clean__isnull=False)
        .order_by("work_completed", "id")
        .values_list("work_completed", "value_clean")
    )
    return {"rows": rows, "label": candidate.name}


def _companion_series(series):
    """Candidate overlay series: same unit, same tier, enabled, not self."""
    return list(
        models.SpcSeries.objects.filter(
            unit=series.unit, enabled=True, tier=series.tier
        )
        .exclude(pk=series.pk)
        .order_by("name")
        .values("pk", "name")[:25]
    )


def _series_delta(series, event):
    """Suggested signed centre change for one series at the event date.

    With a boundary already present (PELT-detected or previously confirmed)
    it is the segment-centre delta; for an open candidate it is the median
    of the clean points after the date minus the median before it.
    """
    segments = list(series.segments.order_by("valid_from"))
    for seg in segments:
        if local_date(seg.valid_from) != event.date:
            continue
        prev = [s for s in segments if s.valid_from < seg.valid_from]
        if prev and seg.centre is not None and prev[-1].centre is not None:
            return seg.centre - prev[-1].centre

    start = timezone.make_aware(
        datetime.datetime(event.date.year, event.date.month, event.date.day)
    )
    before = [
        v
        for v in series.points.filter(work_completed__lt=start, filtered=False)
        .order_by("-work_completed")
        .values_list("value_clean", flat=True)[:20]
        if v is not None
    ]
    after = [
        v
        for v in series.points.filter(work_completed__gte=start, filtered=False)
        .order_by("work_completed")
        .values_list("value_clean", flat=True)[:20]
        if v is not None
    ]
    if before and after:
        return statistics.median(after) - statistics.median(before)
    return None


def _series_deltas(event):
    """[(series, suggested centre delta)] for the pre-filled magnitude."""
    return [
        (series, _series_delta(series, event))
        for series in event.affected_series.all().order_by("name")
    ]


@login_required
@xframe_options_sameorigin
def weekly_review(request, class_slug=None):
    """Weekly physics review (task 6.2 / design D7): red/amber table, ranked
    candidates with coincidences in age buckets (the first-recompute backlog
    is large — bulk dismiss keeps day one usable), noise-changed signals,
    filtered-value summaries and the fleet heatmap. Gated to
    ``SPC_REVIEW_GROUPS``. Class tabs scope the page (Treatment default)."""
    if not user_is_reviewer(request.user):
        return HttpResponseForbidden("SPC review access required.")

    classes = load_dashboard_config().classes
    cls = next((c for c in classes if c.slug == class_slug), None)

    if request.method == "POST" and request.POST.get("action") == "dismiss":
        pks = [int(pk) for pk in request.POST.getlist("pks")]
        dismissed = 0
        for pk in pks:
            event = models.SpcEvent.objects.filter(
                pk=pk, status=models.SpcEvent.STATUS_CANDIDATE
            ).first()
            if event is not None:
                events_service.reject_event(
                    event, request.user, note="Bulk dismissed from weekly review."
                )
                dismissed += 1
        messages.success(request, "Dismissed %d candidate(s)." % dismissed)
        # the dismissed candidates must not reappear from a cached context
        for scope in ("all", *(c.slug for c in classes)):
            cache.delete(f"{REVIEW_CACHE_KEY}:{scope}")
        if cls is not None:
            return redirect("spc:review-class", class_slug=cls.slug)
        return redirect("spc:review")

    # same context the Mon 06:30 snapshot renders (services/review_snapshot),
    # cached per class scope like every other assembled surface (10 min TTL,
    # count-validated, ?fresh=1 forces a rebuild)
    scope = cls.slug if cls is not None else "all"
    total = models.SpcSeries.objects.filter(enabled=True).count()
    key = f"{REVIEW_CACHE_KEY}:{scope}"
    cached = None if request.GET.get("fresh") else cache.get(key)
    if cached is not None and cached[0] == total:
        context = cached[1]
    else:
        context = review_snapshot_service.review_context(
            cls.unit_types if cls is not None else None
        )
        cache.set(key, (total, context), REVIEW_CACHE_TTL)
    context["class_slug"] = cls.slug if cls is not None else "all"
    context["class_tabs"] = [(c.slug, c.label) for c in classes] + [("all", "All")]
    return render(request, "spc/review.html", context)


@login_required
@xframe_options_sameorigin
def event_confirm(request, pk):
    """GET: pre-filled dialog. POST: confirm or reject, then recompute."""
    event = get_object_or_404(models.SpcEvent, pk=pk)
    if not user_is_reviewer(request.user):
        return HttpResponseForbidden("SPC review access required.")

    if request.method == "POST":
        note = (request.POST.get("note") or "").strip()
        if request.POST.get("action") == "reject":
            events_service.reject_event(event, request.user, note=note)
            messages.success(request, "Event #%s rejected." % event.pk)
        else:
            series_pks = [int(pk) for pk in request.POST.getlist("series")]
            if not series_pks:
                # an unscoped inferred/manual event would apply to nothing
                # (machine-wide is reserved for imported scanner events)
                messages.error(
                    request,
                    "Tick at least one affected series — an event with no "
                    "series ticked would have no effect.",
                )
                return redirect("spc:event-confirm", pk=event.pk)
            label = request.POST.get("type") or event.type
            if label != event.type:
                events_service.label_event(event, label)
            series_pks = [int(pk) for pk in request.POST.getlist("series")]
            adjustment = (request.POST.get("adjustment") or "").strip()
            # calibration/service/component labels always log a service event;
            # the checkbox additionally requests one for any other label
            create_service_event = (
                request.POST.get("service_log") == "on"
                or label in events_service.SERVICE_TYPE_BY_LABEL
            )
            events_service.confirm_event(
                event,
                request.user,
                series_pks=series_pks,
                adjustment=float(adjustment) if adjustment else None,
                note=note,
                create_service_event=create_service_event,
            )
            messages.success(
                request,
                "Event #%s confirmed — affected series recomputed." % event.pk,
            )
        return redirect("spc:event-confirm", pk=event.pk)

    series_rows = _series_deltas(event)
    deltas = [abs(d) for _s, d in series_rows if d is not None]
    context = {
        "event": event,
        "series_rows": series_rows,
        "suggested_magnitude": max(deltas) if deltas else None,
        "coincidences": coincidence_scan(event.unit, event.date),
        "types": models.SpcEvent.TYPES,
        "service_labels": sorted(events_service.SERVICE_TYPE_BY_LABEL),
    }
    return render(request, "spc/event_confirm.html", context)


CATALOG_CACHE_KEY = "spc_tolerance_catalog"
#: the cold build replays the scope resolution (~30 s) — cache it process-
#: wide in the shared DatabaseCache and refresh it nightly (design D6)
CATALOG_CACHE_TTL = 60 * 60 * 12

FLAG_CHOICES = (
    "missing",
    "zero_width",
    "one_sided",
    "peer_mismatch",
    "type_mismatch",
)


@login_required
@xframe_options_sameorigin
def tolerances(request):
    """Tolerance catalogue (task 1.10, design D6): every tracked clinical
    test x unit with the tolerance/action band in force, its type, source,
    integrity flags and the MPPG 8.b guideline reference column."""
    if not user_can_view_charts(request.user):
        return HttpResponseForbidden("SPC chart access required.")

    rows = cache.get(CATALOG_CACHE_KEY)
    if rows is None:
        rows = catalog_rows()
        cache.set(CATALOG_CACHE_KEY, rows, CATALOG_CACHE_TTL)

    rows = [dict(row) for row in rows]
    for row in rows:
        row["guideline"] = reference_for(row["test_slug"], row["test_name"])

    area = request.GET.get("area") or ""
    flag = request.GET.get("flag") or ""
    if area:
        rows = [r for r in rows if r["area"] == area]
    if flag in FLAG_CHOICES:
        rows = [r for r in rows if r["flags"].get(flag) or r.get(flag)]

    # keep the area picker complete even when filtered
    all_areas = sorted({r["area"] for r in cache.get(CATALOG_CACHE_KEY) or rows})
    flagged = sum(
        1
        for r in rows
        if any(r["flags"].values()) or r["peer_mismatch"] or r["type_mismatch"]
    )
    return render(
        request,
        "spc/tolerances.html",
        {
            "rows": rows,
            "n_rows": len(rows),
            "flagged": flagged,
            "areas": all_areas,
            "area": area,
            "flag": flag,
            "flag_choices": FLAG_CHOICES,
            "guideline_citation": load_reference()["citation"],
        },
    )
