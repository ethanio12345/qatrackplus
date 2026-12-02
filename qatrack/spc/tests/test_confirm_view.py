"""Confirm-dialog view tests (change spc-engine 4.5).

Django test client: reviewer sees the pre-filled dialog and confirming
persists; non-reviewers are denied (403); anonymous is bounced to login.
"""

import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from qatrack.accounts.tests import utils as accounts_utils
from qatrack.qa.tests import utils as qa_utils
from qatrack.service_log.models import ServiceEvent
from qatrack.spc import models
from qatrack.spc.services.recompute import recompute_series


def _aware(y, m, d, hour=9):
    return timezone.make_aware(datetime.datetime(y, m, d, hour, 0))


def _seed_series(unit, name="output"):
    import numpy as np

    rng = np.random.default_rng(44)
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=models.SpcSeries.TIER_DAILY,
    )
    values = list(10.0 + rng.normal(0, 0.05, 30)) + list(
        10.02 + rng.normal(0, 0.05, 30)
    )
    t = _aware(2026, 1, 1)
    for v in values:
        t += datetime.timedelta(hours=24)
        models.SpcPoint.objects.create(
            series=series, work_completed=t, value_raw=v, value_clean=v
        )
    return series


class ConfirmViewTestBase(TestCase):
    def setUp(self):
        self.unit = qa_utils.create_unit(name="LA524")
        self.series = _seed_series(self.unit)
        self.event = models.SpcEvent.objects.create(
            unit=self.unit,
            date=datetime.date(2026, 1, 31),
            type=models.SpcEvent.TYPE_UNKNOWN,
            source=models.SpcEvent.SOURCE_INFERRED,
            status=models.SpcEvent.STATUS_CANDIDATE,
            note="step detected",
        )
        self.event.affected_series.set([self.series])
        recompute_series(self.series)
        self.url = reverse("spc:event-confirm", kwargs={"pk": self.event.pk})

    def _user_in_group(self, group_name="Physicist", uname="reviewer"):
        # plain user: the group membership is what must grant access
        user = accounts_utils.create_user(
            uname=uname, is_superuser=False, is_staff=False
        )
        from django.contrib.auth.models import Group

        user.groups.add(Group.objects.get_or_create(name=group_name)[0])
        return user


class TestConfirmDialog(ConfirmViewTestBase):
    def test_reviewer_gets_prefilled_dialog(self):
        client = self.client_class()
        client.force_login(self._user_in_group())
        response = client.get(self.url)
        assert response.status_code == 200
        # series pre-ticked and magnitude suggested from segment centres
        content = response.content.decode()
        assert 'name="series"' in content
        assert "checked" in content
        assert self.event.note in content
        assert response.context["suggested_magnitude"] is not None

    def test_confirm_persists_and_recomputes(self):
        client = self.client_class()
        user = self._user_in_group()
        client.force_login(user)
        response = client.post(
            self.url,
            {
                "action": "confirm",
                "type": models.SpcEvent.TYPE_MACHINE_CALIBRATION,
                "series": [str(self.series.pk)],
                "adjustment": "0.02",
                "note": "after monthly cal",
            },
        )
        assert response.status_code == 302
        self.event.refresh_from_db()
        assert self.event.status == models.SpcEvent.STATUS_CONFIRMED
        assert self.event.type == models.SpcEvent.TYPE_MACHINE_CALIBRATION
        assert self.event.adjustment_amount == 0.02
        assert self.event.confirmed_by == user
        assert self.series.segments.count() == 2  # boundary enforced

    def test_confirm_creates_service_log_when_ticked(self):
        client = self.client_class()
        client.force_login(self._user_in_group())
        client.post(
            self.url,
            {
                "action": "confirm",
                "type": models.SpcEvent.TYPE_MACHINE_CALIBRATION,
                "series": [str(self.series.pk)],
                "adjustment": "",
                "note": "",
                "service_log": "on",
            },
        )
        self.event.refresh_from_db()
        assert self.event.service_event is not None
        assert ServiceEvent.all_objects.count() == 1

    def test_zero_ticked_series_is_refused(self):
        """A2: an unscoped confirm must not silently become machine-wide."""
        client = self.client_class()
        client.force_login(self._user_in_group())
        client.post(
            self.url,
            {"action": "confirm", "type": "unknown", "series": [], "note": ""},
        )
        self.event.refresh_from_db()
        assert self.event.status == models.SpcEvent.STATUS_CANDIDATE  # untouched
        assert self.series.segments.count() == 1  # no boundary applied

    def test_reject_via_dialog(self):
        client = self.client_class()
        client.force_login(self._user_in_group())
        response = client.post(
            self.url,
            {"action": "reject", "type": models.SpcEvent.TYPE_UNKNOWN, "note": "drift"},
        )
        assert response.status_code == 302
        self.event.refresh_from_db()
        assert self.event.status == models.SpcEvent.STATUS_REJECTED
        assert self.series.segments.count() == 1  # no boundary


class TestConfirmAccessControl(ConfirmViewTestBase):
    def test_non_reviewer_denied(self):
        client = self.client_class()
        # "Therapist" is not a review group
        client.force_login(
            self._user_in_group(group_name="Therapist", uname="therapist")
        )
        assert client.get(self.url).status_code == 403
        assert (
            client.post(self.url, {"action": "confirm", "series": []}).status_code
            == 403
        )
        self.event.refresh_from_db()
        assert self.event.status == models.SpcEvent.STATUS_CANDIDATE  # untouched

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(self.url)
        assert response.status_code == 302
        assert "login" in response["Location"]

    def test_setting_overrides_default_groups(self):
        from django.test import override_settings

        client = self.client_class()
        therapist = self._user_in_group(group_name="Therapist", uname="therapist2")
        client.force_login(therapist)
        with override_settings(SPC_REVIEW_GROUPS=["Therapist"]):
            assert client.get(self.url).status_code == 200
