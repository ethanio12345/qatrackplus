"""Model-level tests for the SPC app (change ``spc-engine``, tasks 1.3/1.4)."""

import datetime

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.spc import models
from qatrack.units import models as unit_models

pytestmark = pytest.mark.django_db


def make_unit(number=1, name="TestLinac"):
    utype, _ = unit_models.UnitType.objects.get_or_create(name="Treatment LINAC")
    return unit_models.Unit.objects.create(
        number=number, name=name, type=utype, date_acceptance=datetime.date.today()
    )


def make_test(slug="beam_output", name="Beam output"):
    cat, _ = qa_models.Category.objects.get_or_create(name="SPC")
    user, _ = get_user_model().objects.get_or_create(
        username="internal", defaults={"is_staff": True}
    )
    return qa_models.Test.objects.create(
        name=name,
        slug=slug,
        type="simple",
        category=cat,
        created_by=user,
        modified_by=user,
    )


def make_series(
    unit=None, test=None, kind=models.SpcSeries.KIND_RAW, slug=None, **kwargs
):
    unit = unit or make_unit()
    if kind == models.SpcSeries.KIND_RAW and test is None:
        test = make_test()
    stored_test = test if kind == models.SpcSeries.KIND_RAW else None
    return models.SpcSeries.objects.create(
        unit=unit,
        test=stored_test,
        derived_kind=kind,
        slug=slug or f"{unit.number}:{getattr(stored_test, 'slug', None)}:{kind}",
        name="series",
        tier=models.SpcSeries.TIER_DAILY,
        **kwargs,
    )


class TestSpcSeries:
    def test_identity_constraint_blocks_duplicates(self):
        s = make_series()
        with pytest.raises(IntegrityError):
            make_series(unit=s.unit, test=s.test, slug="dup-raw")

    def test_slug_is_unique(self):
        s = make_series()
        with pytest.raises(IntegrityError):
            make_series(unit=s.unit, slug=s.slug)

    def test_derived_series_is_distinct_and_testless(self):
        s = make_series()
        d = make_series(
            unit=s.unit,
            test=s.test,
            kind=models.SpcSeries.KIND_BANK_RESIDUAL,
            slug="res",
        )
        assert d.derived_kind == models.SpcSeries.KIND_BANK_RESIDUAL
        assert d.test_id is None
        assert d.source_series_id is None  # set by the ingestion service when created

    def test_energy_is_not_identity(self):
        s = make_series()
        s.energy = "6x"
        s.save()
        s.refresh_from_db()
        assert s.energy == "6x"
        # identity fields unchanged
        assert models.SpcSeries.objects.filter(unit=s.unit, test=s.test).count() == 1


class TestSpcPoint:
    def test_filtered_point_is_retained(self):
        s = make_series()
        p = models.SpcPoint.objects.create(
            series=s,
            work_completed=timezone.now(),
            value_raw=83.49,
            value_clean=None,
            filtered=True,
            filter_reason="physical range",
        )
        p.refresh_from_db()
        assert p.filtered is True
        assert p.value_raw == pytest.approx(83.49)
        assert p.filter_reason == "physical range"

    def test_provisional_flag_defaults_false(self):
        s = make_series()
        p = models.SpcPoint.objects.create(
            series=s, work_completed=timezone.now(), value_clean=0.1
        )
        assert p.provisional is False


class TestSpcSignal:
    def test_one_signal_per_point(self):
        s = make_series()
        p = models.SpcPoint.objects.create(
            series=s, work_completed=timezone.now(), value_clean=0.1
        )
        models.SpcSignal.objects.create(
            series=s,
            point=p,
            work_completed=p.work_completed,
            status=models.SpcSignal.STATUS_WARN,
        )
        with pytest.raises(IntegrityError):
            models.SpcSignal.objects.create(
                series=s, point=p, work_completed=p.work_completed
            )


class TestSpcSegment:
    def test_defaults_and_ordering(self):
        s = make_series()
        now = timezone.now()
        early = models.SpcSegment.objects.create(
            series=s, valid_from=now - datetime.timedelta(days=2)
        )
        late = models.SpcSegment.objects.create(
            series=s,
            valid_from=now,
            source=models.SpcSegment.SOURCE_EVENT,
            status=models.SpcSegment.STATUS_CONFIRMED,
        )
        assert early.status == models.SpcSegment.STATUS_PROVISIONAL
        assert list(models.SpcSegment.objects.filter(series=s)) == [early, late]


class TestSpcEvent:
    def test_defaults_and_types(self):
        u = make_unit()
        e = models.SpcEvent.objects.create(unit=u, date=datetime.date.today())
        assert e.status == models.SpcEvent.STATUS_CANDIDATE
        assert e.type == models.SpcEvent.TYPE_UNKNOWN
        types = {t[0] for t in models.SpcEvent.TYPES}
        assert {
            models.SpcEvent.TYPE_MPC_REBASELINE,
            models.SpcEvent.TYPE_SOFTWARE_UPGRADE,
            models.SpcEvent.TYPE_MACHINE_CALIBRATION,
            models.SpcEvent.TYPE_PLANNED_SERVICE,
            models.SpcEvent.TYPE_COMPONENT_REPLACED,
            models.SpcEvent.TYPE_EPID_CALIBRATION,
            models.SpcEvent.TYPE_DATA_ERROR,
            models.SpcEvent.TYPE_UNKNOWN,
        } == types

    def test_affects_selected_series_only(self):
        s = make_series()
        e = models.SpcEvent.objects.create(unit=s.unit, date=datetime.date.today())
        e.affected_series.add(s)
        assert list(e.affected_series.all()) == [s]


class TestSpcForecastAndFleet:
    def test_forecast_defaults_insufficient(self):
        s = make_series()
        f = models.SpcForecast.objects.create(series=s, as_of=timezone.now())
        assert f.state == models.SpcForecast.STATE_INSUFFICIENT

    def test_fleet_stat_holds_deviations(self):
        fs = models.FleetStat.objects.create(
            metric_family="isocenter_size",
            date=datetime.date.today(),
            median=0.9,
            mad=0.02,
            deviations={1: 1.5, 2: -0.5},
        )
        assert fs.deviations[1] == 1.5
        assert "isocenter_size" in str(fs)
