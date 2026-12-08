"""Leaf bank view tests (change spc-clinical-boards, task 3.2, design D11).

Aggregation: latest residual per derived leaf series with (position, bank)
axes parsed from the source slugs; a standout leaf is rankable. The heat
map renders bank × position cells with drill-down to the leaf charts. The
D11 performance guard: the view renders ≤ 1 s with 360 seeded leaf series
(on-the-fly latest-point query, no precompute).
"""

import datetime
import re
import time

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services.leaf_bank import leaf_bank_data


def _leaf_source(unit, position, bank, leaf, energy="6x"):
    """A raw leaf series whose test slug follows the QCPump convention
    (beam-group prefixed, hence energy-unique slugs/names)."""
    slug = (
        f"u{unit.pk}_beamgroup{energy}_collimationdevices_mlcposition{position}"
        f"_mlcleaves{bank}_mlcleaf{leaf}"
    )
    user, _ = User.objects.get_or_create(
        username="leaf_tests", defaults={"is_staff": True}
    )
    test = qa_models.Test.objects.create(
        name=f"MPC Leaf {unit.name} {energy} pos{position} {bank}{leaf}",
        slug=slug,
        type="simple",
        category=qa_utils.create_category(),
        created_by=user,
        modified_by=user,
    )
    return models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=f"Leaf {energy} {bank.upper()}{leaf}",
        tier="monthly",
        energy=energy,
    )


def _leaf_series(unit, source, residual_latest=0.0):
    derived = models.SpcSeries.objects.create(
        unit=unit,
        test=None,
        derived_kind=models.SpcSeries.KIND_BANK_RESIDUAL,
        source_series=source,
        transform={"kind": "bank_residual", "group": ["position", "bank"]},
        slug=f"u{unit.pk}:{source.pk}:{models.SpcSeries.KIND_BANK_RESIDUAL}",
        name=f"{source.name} [{models.SpcSeries.KIND_BANK_RESIDUAL}]",
        tier=source.tier,
    )
    start = timezone.now() - datetime.timedelta(days=6)
    for i in range(4):
        value = residual_latest if i == 3 else 0.01
        models.SpcPoint.objects.create(
            series=derived,
            work_completed=start + datetime.timedelta(days=i),
            value_raw=value,
            value_clean=value,
        )
    return derived


def _unit(name="LEAF: H200017"):
    tipe = qa_utils.create_unit_type(name="TrueBeam")
    return qa_utils.create_unit(name=name, tipe=tipe)


class TestLeafBankAggregation:
    """Aggregation service on a small synthetic machine."""

    def test_standout_leaf_ranked_first(self, db):
        unit = _unit("LEAFA: H200018")
        pks = {}
        for position, bank in ((1, "a"), (2, "a"), (3, "a"), (1, "b")):
            source = _leaf_source(unit, position, bank, leaf=position)
            residual = 0.5 if (position == 2 and bank == "a") else 0.01
            derived = _leaf_series(unit, source, residual_latest=residual)
            pks[(bank, position)] = derived.pk

        bank_map = leaf_bank_data(unit)
        assert bank_map.banks == ["a", "b"]
        assert sorted(bank_map.positions) == [1, 2, 3]
        assert bank_map.n_leaves == 4
        standout = bank_map.cells[("a", 2)]
        assert standout.rank == 1
        assert standout.residual == 0.5
        assert standout.intensity == 1.0
        assert standout.series_pk == pks[("a", 2)]
        assert bank_map.max_abs_residual == 0.5
        # every cell knows its drill-down chart
        assert all(c.series_pk for c in bank_map.cells.values())

    def test_energy_filter(self, db):
        unit = _unit("LEAFB: H200019")
        for energy in ("6x", "10x"):
            source = _leaf_source(unit, 1, "a", leaf=1, energy=energy)
            source.energy = energy
            source.save(update_fields=["energy", "modified"])
            _leaf_series(unit, source)
        bank_map = leaf_bank_data(unit, energy="10x")
        assert bank_map.n_leaves == 1

    def test_unparseable_slug_skipped(self, db):
        unit = _unit("LEAFC: H200020")
        test = qa_models.Test.objects.create(
            name="Not a leaf",
            slug="output_constancy",
            type="simple",
            category=qa_utils.create_category(),
            created_by=User.objects.get_or_create(
                username="leaf_tests", defaults={"is_staff": True}
            )[0],
            modified_by=User.objects.get_or_create(
                username="leaf_tests", defaults={"is_staff": True}
            )[0],
        )
        source = models.SpcSeries.objects.create(
            unit=unit,
            test=test,
            derived_kind=models.SpcSeries.KIND_RAW,
            slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
            name="Not a leaf",
            tier="monthly",
        )
        models.SpcSeries.objects.create(
            unit=unit,
            test=None,
            derived_kind=models.SpcSeries.KIND_BANK_RESIDUAL,
            source_series=source,
            transform={"kind": "bank_residual"},
            slug=f"u{unit.pk}:{source.pk}:{models.SpcSeries.KIND_BANK_RESIDUAL}",
            name="derived",
        )
        bank_map = leaf_bank_data(unit)
        assert bank_map.n_leaves == 0
        assert bank_map.cells == {}


@override_settings(ROOT_URLCONF="qatrack.urls")
class TestLeafBankView(TestCase):
    """Heat map rendering, drill-down links, vocabulary, performance."""

    @classmethod
    def setUpTestData(cls):
        cls.unit = _unit("LEAFD: H200021")
        cls.pks = {}
        for position in range(1, 4):
            for bank in ("a", "b"):
                source = _leaf_source(cls.unit, position, bank, leaf=position)
                residual = 0.4 if (position == 3 and bank == "b") else 0.01
                derived = _leaf_series(cls.unit, source, residual_latest=residual)
                cls.pks[(bank, position)] = derived.pk
        cls.user = User.objects.create_user("leafview", "x@y.z", "pw")
        cls.user.user_permissions.add(
            Permission.objects.get(codename="can_view_charts")
        )

    def setUp(self):
        cache.delete(
            f"spc_unit_board_context:leafbank:{self.unit.pk}:"
            f"{slugify(self.unit.name)}"
        )
        self.client.force_login(self.user)

    def tearDown(self):
        cache.delete(
            f"spc_unit_board_context:leafbank:{self.unit.pk}:"
            f"{slugify(self.unit.name)}"
        )

    def _get(self):
        url = reverse("spc:leaf-bank", kwargs={"pk": self.unit.pk})
        response = self.client.get(url)
        assert response.status_code == 200
        return response.content.decode()

    def test_heat_map_and_drilldown(self):
        html = self._get()
        assert "bank × position" in html
        # bank columns + position rows
        assert ">A</th>" in html and ">B</th>" in html
        assert "<th >3</th>" in html or ">3</th>" in html
        # every leaf cell links to its chart (drill-down)
        for pk in self.pks.values():
            assert reverse("spc:series-chart", args=[pk]) in html
        assert "0.400" in html  # the standout cell's residual value

    def test_no_clinical_vocabulary(self):
        body = self._get()
        body = body[body.index('class="page-header"') :]
        for forbidden in ("red", "amber", "clinical"):
            assert not re.search(rf"\b{forbidden}\b", body.lower()), forbidden

    def test_performance_360_leaves_under_one_second(self):
        """The D11 guard: 360 seeded leaf series render in ≤ 1 s."""
        perf_unit = _unit("LEAFE: H200022")
        # 3 energies × 2 banks × 60 positions = 360 leaf series
        for energy in ("6x", "10x", "18x"):
            for bank in ("a", "b"):
                for position in range(1, 61):
                    source = _leaf_source(
                        perf_unit, position, bank, leaf=position, energy=energy
                    )
                    _leaf_series(perf_unit, source)
        cache.delete(f"spc_unit_board_context:leafbank:{perf_unit.pk}:{perf_unit.name}")
        url = reverse("spc:leaf-bank", kwargs={"pk": perf_unit.pk})
        start = time.monotonic()
        response = self.client.get(url)
        elapsed = time.monotonic() - start
        assert response.status_code == 200
        assert elapsed <= 1.0, f"leaf bank took {elapsed:.2f}s (>1s)"
