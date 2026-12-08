"""MLC leaf bank aggregation (change spc-clinical-boards, task 3.2, D11).

A bank × leaf heat map per machine: the latest stored residual per derived
leaf series, computed on the fly from SpcPoint rows — no precomputed
aggregate, no new model. D11's measured budget: the latest-point-per-leaf
query over all 360 leaves of a unit takes ~39 ms, so the view renders well
inside a second; a perf test guards it.

Leaf identity: derived leaf series carry ``derived_kind=bank_residual`` and
point at their source via ``source_series``; the (position, bank) axes come
from the LEAF_RE parse of the source series' test slug — the slugs follow
the QCPump convention ``mlcpositionNN...mlcleavesA...mlcleafNN`` and do not
carry bank/leaf identity themselves (design D11).
"""

import datetime
from dataclasses import dataclass, field

from django.db.models import Count, OuterRef, Subquery
from django.utils import timezone

from qatrack.spc import models
from qatrack.spc.scope import LEAF_RE


@dataclass
class LeafCell:
    """One (bank, position) cell: the leaf's latest residual state."""

    series_pk: int
    position: int
    bank: str
    leaf: int
    residual: float | None = None
    last_date: datetime.datetime | None = None
    n_points: int = 0
    source_name: str = ""
    rank: int = 0  # 1 = largest |residual| in the view
    intensity: float = 0.0  # |residual| / max|residual|, for heat colouring

    @property
    def colour(self):
        """A neutral orange heat colour for the cell background — no
        clinical red on any MPC-side surface: intensity → rgba(230,126,34)."""
        alpha = 0.15 + 0.65 * self.intensity
        return f"rgba(230, 126, 34, {alpha:.2f})"


@dataclass
class LeafBank:
    """The unit's bank × position heat map with its drill-down cells."""

    banks: list = field(default_factory=list)
    positions: list = field(default_factory=list)
    cells: dict = field(default_factory=dict)  # (bank, position) -> LeafCell
    max_abs_residual: float = 0.0
    n_leaves: int = 0
    as_of: datetime.datetime | None = None


def leaf_bank_data(unit, energy=None):
    """The bank × leaf heat map for a unit (optionally one source energy).

    One annotated query over the derived leaf series (latest residual per
    series via a correlated subquery — the D11 on-the-fly pattern), the
    (position, bank) axes parsed from the source slugs. Leaves without a
    parseable source slug or without points still occupy their cell as
    empty so the map shape stays honest.
    """
    latest = models.SpcPoint.objects.filter(series=OuterRef("pk")).order_by(
        "-work_completed", "-id"
    )
    leaf_qs = (
        models.SpcSeries.objects.filter(
            unit=unit,
            enabled=True,
            derived_kind=models.SpcSeries.KIND_BANK_RESIDUAL,
        )
        .filter(source_series__test__isnull=False)
        .select_related("source_series", "source_series__test")
        .annotate(
            residual=Subquery(latest.values("value_clean")[:1]),
            last_date=Subquery(latest.values("work_completed")[:1]),
            n_points=Count("points"),
        )
    )
    if energy:
        leaf_qs = leaf_qs.filter(source_series__energy=energy)

    banks: dict[str, set[int]] = {}
    cells: dict[tuple[str, int], LeafCell] = {}
    n_leaves = 0
    as_of = None
    for series in leaf_qs:
        match = LEAF_RE.search(series.source_series.test.slug or "")
        if not match:
            continue
        position = int(match.group("position"))
        bank = match.group("bank").lower()
        banks.setdefault(bank, set()).add(position)
        n_leaves += 1
        cell = LeafCell(
            series_pk=series.pk,
            position=position,
            bank=bank,
            leaf=int(match.group("leaf")),
            residual=series.residual,
            last_date=series.last_date,
            n_points=series.n_points or 0,
            source_name=series.source_series.name,
        )
        if cell.last_date is not None and (as_of is None or cell.last_date > as_of):
            as_of = cell.last_date
        cells[(bank, position)] = cell

    # rank by |residual| so a single problem leaf is findable (spec)
    residuals = [abs(c.residual) for c in cells.values() if c.residual is not None]
    max_abs = max(residuals, default=0.0)
    ranked = sorted(
        (c for c in cells.values() if c.residual is not None),
        key=lambda c: abs(c.residual),
        reverse=True,
    )
    for i, cell in enumerate(ranked, start=1):
        cell.rank = i
        cell.intensity = abs(cell.residual) / max_abs if max_abs else 0.0

    all_positions = sorted(set().union(*banks.values())) if banks else []
    return LeafBank(
        banks=sorted(banks),
        positions=all_positions,
        cells=cells,
        max_abs_residual=max_abs,
        n_leaves=n_leaves,
        as_of=as_of,
    )


def heat_colour(cell):
    """A neutral orange heat colour for the cell background (no clinical
    red on any MPC-side surface): intensity → rgba(230, 126, 34, α)."""
    alpha = 0.15 + 0.65 * cell.intensity
    return f"rgba(230, 126, 34, {alpha:.2f})"


def leaf_units_map():
    """Units that have enabled leaf series — the MPC board's bank-view
    links. ``{unit_pk: unit_name}``."""
    rows = (
        models.SpcSeries.objects.filter(
            enabled=True, derived_kind=models.SpcSeries.KIND_BANK_RESIDUAL
        )
        .values_list("unit_id", "unit__name")
        .distinct()
    )
    return dict(rows)


def stale_leaf_count(bank_map, now=None):
    """Leaves with no reading within the daily cadence window (7 d) — the
    bank view's staleness footnote."""
    now = now or timezone.now()
    cutoff = now - datetime.timedelta(days=7)
    return sum(
        1
        for c in bank_map.cells.values()
        if c.last_date is None or c.last_date < cutoff
    )
