"""Weekly review + fleet heatmap tests (change spc-engine, tasks 6.2 + 6.3)."""

import datetime

import numpy as np
from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from qatrack.qa import models as qa_models
from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.services import fleet


def _reviewer(name="phys"):
    user = User.objects.create_user(username=name, password="pw")
    group, _ = Group.objects.get_or_create(name="Physicist")
    user.groups.add(group)
    return user


def _unit_series(
    name,
    unit_name,
    centre=1.0,
    n=40,
    tier="daily",
    fleet=False,
    family="isocentergroup_isocentererror_mm",
):
    unit = qa_utils.create_unit(name=unit_name)
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=tier,
        metric_family=family if fleet else "",
        fleet_eligible=fleet,
    )
    segment = models.SpcSegment.objects.create(
        series=series,
        valid_from=timezone.make_aware(datetime.datetime(2026, 1, 1)),
        source=models.SpcSegment.SOURCE_INITIAL,
        centre=centre,
        sigma_mr=0.05,
        n_points=n,
    )
    t = timezone.make_aware(datetime.datetime(2026, 1, 1))
    rng = np.random.default_rng(abs(hash(name)) % 1000)
    for v in centre + rng.normal(0, 0.05, n):
        t += datetime.timedelta(hours=24)
        point = models.SpcPoint.objects.create(
            series=series,
            segment=segment,
            work_completed=t,
            value_raw=float(v),
            value_clean=float(v),
        )
    return series, segment, point


def _clear_surface_caches():
    """Assembled surfaces are TTL-cached (caching directive): tests start
    cold. Deletes every scope of each cached context."""
    from django.core.cache import cache

    for key in (
        "spc_dashboard_context",
        "spc_mpc_context",
        "spc_review_context:all",
        "spc_review_context:treatment",
        "spc_review_context:simulation",
        "spc_review_context:dosimetry",
    ):
        cache.delete(key)


class ReviewBase(TestCase):
    def setUp(self):
        _clear_surface_caches()
        self.reviewer = _reviewer()
        self.client.force_login(self.reviewer)


class TestWeeklyReview(ReviewBase):
    def test_red_amber_table_and_deep_link(self):
        """The review red/amber list is the CLINICAL state (task 2.9): a
        monthly series' latest imported action verdict makes it red with
        the myQA source label and warning-range duration; the stored
        forecast row shows only as the trend glyph."""
        series, _seg, _pt = _unit_series("raser", "LA524", tier="monthly")
        models.SpcForecast.objects.create(
            series=series,
            as_of=timezone.now(),
            state=models.SpcForecast.STATE_RED,
        )
        # a clinical red: latest point sourced from an action-verdict instance
        user, _ = User.objects.get_or_create(
            username="review_tests", defaults={"is_staff": True}
        )
        uti = qa_models.UnitTestInfo.objects.create(unit=series.unit, test=series.test)
        tli = qa_utils.create_test_list_instance(work_completed=timezone.now())
        ti = qa_utils.create_test_instance(
            tli,
            unit_test_info=uti,
            value=1.0,
            work_completed=timezone.now(),
            status=qa_utils.create_status(),
        )
        ti.pass_fail = "action"
        ti.save(calculate_pass_fail=False)
        models.SpcPoint.objects.create(
            series=series,
            test_instance=ti,
            segment=(
                _seg
                if False
                else models.SpcSegment.objects.filter(series=series).first()
            ),
            work_completed=timezone.now(),
            value_raw=1.0,
            value_clean=1.0,
        )
        response = self.client.get(reverse("spc:review"))
        assert response.status_code == 200
        content = response.content.decode()
        assert "LA524" in content and "raser" in content
        assert "red" in content
        assert "myQA" in content  # source label on the clinical row
        assert "1 session" in content  # warning-range duration column
        assert "Data coverage:" in content  # coverage summary row
        assert reverse("spc:series-chart", args=[series.pk]) in content
        # no sign-off control anywhere on the page
        assert "sign-off" not in content.lower()
        assert 'name="signoff"' not in content

    def test_candidates_ranked_with_confirm_links(self):
        series, _seg, _pt = _unit_series("candser", "OBK15")
        event = models.SpcEvent.objects.create(
            unit=series.unit,
            date=datetime.date(2026, 11, 20),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        event.affected_series.add(series)
        response = self.client.get(reverse("spc:review"))
        content = response.content.decode()
        assert reverse("spc:event-confirm", args=[event.pk]) in content

    def test_candidate_age_buckets(self):
        series, _seg, _pt = _unit_series("bucketser", "CST15")
        today = timezone.localdate()
        for delta in (1, 20, 90):
            event = models.SpcEvent.objects.create(
                unit=series.unit,
                date=today - datetime.timedelta(days=delta),
                type=models.SpcEvent.TYPE_UNKNOWN,
                source=models.SpcEvent.SOURCE_INFERRED,
                status=models.SpcEvent.STATUS_CANDIDATE,
            )
            event.affected_series.add(series)
        response = self.client.get(reverse("spc:review"))
        content = response.content.decode()
        assert "this week" in content and "this month" in content and "older" in content

    def test_bulk_dismiss_rejects_selected_candidates(self):
        series, _seg, _pt = _unit_series("bulkser", "LA224")
        ev1 = models.SpcEvent.objects.create(
            unit=series.unit,
            date=datetime.date(2026, 11, 1),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        ev1.affected_series.add(series)
        ev2 = models.SpcEvent.objects.create(
            unit=series.unit,
            date=datetime.date(2026, 11, 2),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
        )
        ev2.affected_series.add(series)
        response = self.client.post(
            reverse("spc:review"), {"action": "dismiss", "pks": [ev1.pk]}
        )
        assert response.status_code == 302
        ev1.refresh_from_db()
        ev2.refresh_from_db()
        assert ev1.status == models.SpcEvent.STATUS_REJECTED
        assert ev2.status == models.SpcEvent.STATUS_CANDIDATE  # untouched

    def test_noise_changed_listed(self):
        series, _seg, point = _unit_series("noiseser", "LA524", n=20)
        models.SpcSignal.objects.create(
            series=series,
            point=point,
            work_completed=point.work_completed,
            rule_outcomes={"noise_changed": True},
            status="warn",
            noise_changed=True,
        )
        content = self.client.get(reverse("spc:review")).content.decode()
        assert "noiseser" in content

    def test_non_reviewer_denied(self):
        user = User.objects.create_user(username="outsider", password="pw")
        self.client.force_login(user)
        assert self.client.get(reverse("spc:review")).status_code == 403

    def test_xframe_header(self):
        assert self.client.get(reverse("spc:review"))["X-Frame-Options"] == "SAMEORIGIN"


class TestFleetHeatmap(ReviewBase):
    def test_outlier_ranks_highest_and_output_excluded(self):
        """6.3 acceptance: a seeded isocentre outlier ranks highest in the
        heatmap; dosimetric metrics (fleet_eligible False) are absent."""
        centres = {"LAa": 1.00, "LAb": 1.02, "LAc": 1.40}  # LAc is the outlier
        numbers = {}
        for uname, centre in centres.items():
            series, _seg, _pt = _unit_series(
                f"iso_{uname}", uname, centre=centre, fleet=True
            )
            numbers[uname] = series.unit.number
        # a dosimetric metric must never enter the fleet view
        _out, _seg, pt = _unit_series(
            "beamgroup_beamoutputchange_per_6x",
            "LAa",
            centre=0.4,
            fleet=False,
            family="beamgroup_beamoutputchange",
        )
        models.SpcPoint.objects.create(
            series=_out,
            work_completed=pt.work_completed,
            value_raw=99.0,
            value_clean=99.0,
        )
        result = fleet.refresh_fleet_stats(
            days=400, end_date=datetime.date(2026, 2, 20)
        )
        assert result["families"] == 1  # only the geometry family

        response = self.client.get(reverse("spc:review"))
        content = response.content.decode()
        assert "isocentergroup_isocentererror_mm" in content
        assert "beamgroup_beamoutputchange" not in content

        heatmap = response.context["heatmap"]
        assert heatmap, "heatmap rows expected"
        top = heatmap[0]  # sorted by largest |deviation|
        outlier_unit = max(top.deviations, key=lambda u: abs(top.deviations[u]))
        assert numbers["LAc"] == int(outlier_unit)
        assert abs(top.deviations[outlier_unit]) > abs(
            top.deviations[str(numbers["LAa"])]
        )
