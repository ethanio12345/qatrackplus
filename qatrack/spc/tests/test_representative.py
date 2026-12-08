"""Representative-output service tests (change spc-clinical-boards, task 2.6, D4).

Known-EWMA chains are stored directly on synthetic points (the service
reads stored state; the engine's own EWMA correctness is covered by the
spc-engine tests). Hand-computed: residual chain, spread (trailing RMSE of
reading − previous EWMA), innovation, steady-state uncertainty
(√(λ/(2−λ)) factor), common mode, agreement z.
"""

import datetime
import math

import pytest
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services.representative import (
    SPREAD_POINTS,
    VERDICT_NO_DATA,
    VERDICT_TYPICAL,
    VERDICT_UNUSUAL,
    RepresentativeLevel,
    agreement,
    common_mode,
    representative_levels,
)


def _series(name="Rep: H200003", tier="daily", energy="6MV"):
    unit = qa_utils.create_unit(name=name)
    test = qa_utils.create_test(name=name)
    return models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=tier,
        energy=energy,
    )


def _chain(series, entries, base=None):
    """Points (oldest-first) with explicit (value, ewma) pairs."""
    base = base or (timezone.now() - datetime.timedelta(days=len(entries)))
    points = []
    for i, (value, ewma) in enumerate(entries):
        points.append(
            models.SpcPoint.objects.create(
                series=series,
                work_completed=base + datetime.timedelta(days=i),
                value_raw=value,
                value_clean=value,
                ewma=ewma,
            )
        )
    return points


class TestKnownEwmaChain:
    """Level/expected/innovation/spread on a hand-computed chain."""

    def test_typical_day_innovation_one(self, db):
        series = _series("RepA: H200004")
        # residual +0.1 every step: value_i = ewma_{i−1} + 0.1, ewma_i = value_i
        entries = [(100.0, 100.0)]
        for _ in range(19):
            entries.append((entries[-1][1] + 0.1, entries[-1][1] + 0.1))
        _chain(series, entries)

        level = representative_levels([series])[series.pk]
        assert level.level == pytest.approx(entries[-1][1])
        assert level.expected_today == pytest.approx(entries[-2][1])
        assert level.spread == pytest.approx(0.1)  # every residual 0.1
        assert level.innovation == pytest.approx(1.0)  # 0.1 / 0.1
        assert level.verdict == VERDICT_TYPICAL
        assert level.basis == 19
        # steady-state factor √(λ/(2−λ)) = √(0.2/1.8) = 1/3
        assert level.level_uncertainty == pytest.approx(0.1 / 3.0)
        assert level.as_of is not None
        assert level.stale is False

    def test_unusual_day_flagged(self, db):
        series = _series("RepB: H200005")
        entries = [(100.0, 100.0)]
        for _ in range(19):
            entries.append((entries[-1][1] + 0.1, entries[-1][1] + 0.1))
        # today reads 3.0 above expected: innovation ≈ 19.8 >> 2
        entries.append((entries[-1][1] + 3.0, entries[-1][1] + 3.0))
        _chain(series, entries)

        level = representative_levels([series])[series.pk]
        expected_innovation = 3.0 / math.sqrt((19 * 0.01 + 9.0) / 20)
        assert level.innovation == pytest.approx(expected_innovation)
        assert level.innovation > 2
        assert level.verdict == VERDICT_UNUSUAL

    def test_stale_instrument(self, db):
        series = _series("RepC: H200006")
        entries = [(100.0, 100.0), (100.1, 100.1), (100.1, 100.1)]
        base = timezone.now() - datetime.timedelta(days=12)  # > 7 d daily cadence
        _chain(series, entries, base=base)

        level = representative_levels([series])[series.pk]
        assert level.stale is True
        assert level.verdict == VERDICT_TYPICAL  # chain still evaluates
        assert level.as_of is not None

    def test_basis_capped_at_spread_points(self, db):
        series = _series("RepD: H200007")
        entries = [(100.0, 100.0)]
        for _ in range(69):
            entries.append((entries[-1][1] + 0.1, entries[-1][1] + 0.1))
        _chain(series, entries)
        level = representative_levels([series])[series.pk]
        assert level.basis == SPREAD_POINTS

    def test_no_ewma_chain_is_no_data(self, db):
        series = _series("RepE: H200008")
        _chain(series, [(100.0, None)])  # a single point, no stored EWMA
        level = representative_levels([series])[series.pk]
        assert level.verdict == VERDICT_NO_DATA
        assert level.innovation is None


class TestCommonMode:
    """The unit common mode: weighted mean of the per-energy levels."""

    def test_weighted_mean(self):
        levels = [
            RepresentativeLevel(
                series_pk=1,
                instrument="a",
                energy="6MV",
                level=100.0,
                level_uncertainty=0.1,
                as_of=timezone.now(),
            ),
            RepresentativeLevel(
                series_pk=2,
                instrument="b",
                energy="10MV",
                level=102.0,
                level_uncertainty=0.2,
                as_of=timezone.now(),
            ),
        ]
        cm = common_mode(levels)
        assert cm.level == pytest.approx(101.0)
        # σ of the mean = √(0.1² + 0.2²)/2 = √0.05/2
        assert cm.spread == pytest.approx(math.sqrt(0.05) / 2)
        assert cm.n == 2
        assert cm.stale is False

    def test_stale_when_all_stale(self):
        levels = [
            RepresentativeLevel(
                series_pk=1,
                instrument="a",
                energy="6MV",
                level=100.0,
                level_uncertainty=0.1,
                stale=True,
            ),
        ]
        cm = common_mode(levels)
        assert cm.stale is True

    def test_none_without_levels(self):
        assert common_mode([]) is None


class TestAgreement:
    """Array vs MPC common modes against the combined spread."""

    @staticmethod
    def _levels(cm_level, sigma, n=2, as_of=None):
        return [
            RepresentativeLevel(
                series_pk=i + 1,
                instrument=f"i{i}",
                energy="6MV",
                level=cm_level,
                level_uncertainty=sigma,
                as_of=as_of or timezone.now(),
            )
            for i in range(n)
        ]

    def test_disagreement_flagged(self):
        array = self._levels(100.0, 0.1)
        mpc = self._levels(100.5, 0.1)
        row = agreement(array, mpc)
        assert row is not None
        # each side σ(mean) = √(2·0.01)/2 ≈ 0.0707; combined ≈ 0.1;
        # array reads 0.5 LOW → z = −5 (the verdict uses |z|)
        assert row["verdict"] == "disagree"
        assert row["z"] == pytest.approx(-5.0)
        assert row["delta"] == pytest.approx(-0.5)
        assert row["same_day"] is True

    def test_agreement_within_combined_spread(self):
        array = self._levels(100.0, 0.1)
        mpc = self._levels(100.05, 0.1)
        row = agreement(array, mpc)
        assert row["verdict"] == "agree"
        assert abs(row["z"]) <= 2

    def test_same_day_false_when_dates_differ(self):
        yesterday = timezone.now() - datetime.timedelta(days=1)
        array = self._levels(100.0, 0.1)
        mpc = self._levels(100.0, 0.1, as_of=yesterday)
        row = agreement(array, mpc)
        assert row["same_day"] is False
        assert row["verdict"] == "agree"  # agreement is about the delta

    def test_none_when_a_side_has_no_data(self):
        assert agreement([], self._levels(100.0, 0.1)) is None
        assert agreement(self._levels(100.0, 0.1), []) is None
