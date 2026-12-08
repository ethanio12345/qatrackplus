"""Red/amber notification tests — shadow suppression + enabled digest (6.4)."""

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from qatrack.qa.tests import utils as qa_utils
from qatrack.spc import models
from qatrack.spc.notifications import send_red_amber_digest


def _red_series(name="alertser", unit_name="LA524", state="red"):
    unit = qa_utils.create_unit(name=unit_name)
    test = qa_utils.create_test(name=name)
    series = models.SpcSeries.objects.create(
        unit=unit,
        test=test,
        derived_kind=models.SpcSeries.KIND_RAW,
        slug=f"u{unit.pk}:{test.slug}:{models.SpcSeries.KIND_RAW}",
        name=name,
        tier=models.SpcSeries.TIER_DAILY,
    )
    models.SpcForecast.objects.create(
        series=series,
        as_of=timezone.now(),
        state=state,
    )
    return series


class TestNotifications(TestCase):
    def test_shadow_mode_suppresses_email(self):
        """Spec: a series in red while in shadow mode is visible in the
        review but NO email is sent (SPC_ALERTS_ENABLED defaults False)."""
        _series = _red_series(state="red")
        result = send_red_amber_digest()
        assert result["enabled"] is False
        assert result["sent"] is False
        assert result["suppressed"] == 1
        assert len(mail.outbox) == 0

    @override_settings(
        SPC_ALERTS_ENABLED=True,
        SPC_ALERT_EMAILS=["physicists@example.org"],
        SPC_BASE_URL="http://qatrack.example.org",
    )
    def test_enabled_digest_links_the_chart(self):
        red = _red_series("redser", "LA524", state="red")
        amber = _red_series("amberser", "LA224", state="amber")
        result = send_red_amber_digest()
        assert result["sent"] is True and result["count"] == 2
        assert len(mail.outbox) == 1
        message = mail.outbox[0]
        assert "SPC trend-alert digest" in message.subject
        assert "2 series" in message.subject
        body = message.body
        assert "redser" in body and "amberser" in body
        # forecast states display as trend alerts, never clinical red/amber
        assert "TREND ALERT (HIGH)" in body
        assert "TREND ALERT (MEDIUM)" in body
        assert "[RED" not in body and "[AMBER" not in body
        assert (
            f"http://qatrack.example.org{reverse('spc:series-chart', args=[red.pk])}"
            in body
        )
        assert amber.name in body

    @override_settings(
        SPC_ALERTS_ENABLED=True,
        SPC_ALERT_EMAILS=["physicists@example.org"],
    )
    def test_no_rows_no_email(self):
        result = send_red_amber_digest()
        assert result["sent"] is False
        assert len(mail.outbox) == 0

    @override_settings(SPC_ALERTS_ENABLED=True)
    def test_no_recipients_no_email(self):
        _red_series("recipser", "LA524", state="amber")
        result = send_red_amber_digest()
        assert result["sent"] is False
        assert len(mail.outbox) == 0

    def test_prefix_honoured_in_deep_link(self):
        from qatrack.spc.notifications import deep_link

        series = _red_series("linkser", "LA317")
        with override_settings(FORCE_SCRIPT_NAME="/qatrack"):
            link = deep_link(series)
        assert (
            link
            == f"http://localhost/qatrack{reverse('spc:series-chart', args=[series.pk])}"
        )
