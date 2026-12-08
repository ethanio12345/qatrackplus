"""SPC red/amber notifications (change spc-engine, D7 / task 6.4).

A small daily digest: every series currently in red or amber, with deep
links to its chart (which itself deep-links into the confirm dialog).
Emails go to ``SPC_ALERT_EMAILS`` ONLY when ``SPC_ALERTS_ENABLED`` is true —
the default is shadow mode (states visible in the review, never emailed).
The digest is deliberately per-pass rather than per-transition: a series
wobbling across the amber threshold generates one row in tonight's email,
not a stream.
"""

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse

from qatrack.spc import models

logger = logging.getLogger("qatrack")

FROM_EMAIL_FALLBACK = "root@localhost"


def alerts_enabled():
    return bool(getattr(settings, "SPC_ALERTS_ENABLED", False))


def recipients():
    """Alert recipients: SPC_ALERT_EMAILS when set, else the members of the
    reviewer groups (task 7.4: 'enable alerts for the reviewer groups')."""
    addrs = [
        addr for addr in (getattr(settings, "SPC_ALERT_EMAILS", None) or []) if addr
    ]
    if addrs:
        return addrs
    emails = []
    for user in _reviewer_group_users():
        email = (user.email or "").strip()
        if email:
            emails.append(email)
    return emails


def _reviewer_group_users():
    """Active users in any SPC_REVIEW_GROUPS group (unset -> nobody)."""
    from django.contrib.auth.models import User

    group_names = getattr(settings, "SPC_REVIEW_GROUPS", None) or []
    if not group_names:
        return User.objects.none()
    return User.objects.filter(groups__name__in=group_names, is_active=True).distinct()


def base_url():
    return (getattr(settings, "SPC_BASE_URL", "") or "http://localhost").rstrip("/")


def current_red_amber():
    """Latest forecast row per series whose state is red or amber."""
    rows, seen = [], set()
    qs = (
        models.SpcForecast.objects.filter(
            state__in=(
                models.SpcForecast.STATE_RED,
                models.SpcForecast.STATE_AMBER,
            )
        )
        .select_related("series", "series__unit")
        .order_by("series_id", "-as_of")
    )
    for row in qs:
        if row.series_id not in seen:
            seen.add(row.series_id)
            rows.append(row)
    return rows


def trend_alert_label(state):
    """Display wording for a stored forecast state (task 2.10).

    Forecast states surface as trend alerts, never as clinical red/amber:
    ``red`` → 'trend alert (high)', ``amber`` → 'trend alert (medium)'.
    Stored values are unchanged — this is presentation only.
    """
    return {
        "red": "trend alert (high)",
        "amber": "trend alert (medium)",
    }.get(state, f"trend alert ({state})" if state else "trend alert")


def deep_link(series):
    """Absolute chart URL honouring the deployment prefix."""
    prefix = getattr(settings, "FORCE_SCRIPT_NAME", "") or ""
    path = reverse("spc:series-chart", args=[series.pk])
    return f"{base_url()}{prefix}{path}"


def send_red_amber_digest():
    """Email the trend-alert digest when enabled; never send in shadow mode.

    Returns a summary dict ({"sent": bool, ...}) — safe to call from the
    nightly pass unconditionally. (The function keeps its historical name;
    the states it reports display as trend alerts, task 2.10.)
    """
    rows = current_red_amber()
    if not alerts_enabled():
        logger.info(
            "SPC alerts disabled (shadow mode): %d trend-alert series suppressed",
            len(rows),
        )
        return {"enabled": False, "sent": False, "suppressed": len(rows)}
    addrs = recipients()
    if not rows or not addrs:
        return {"enabled": True, "sent": False, "reason": "nothing to send"}

    lines = []
    for row in rows:
        series = row.series
        lines.append(
            f"[{trend_alert_label(row.state).upper()}] {series.unit.name} — {series.name}\n"
            f"         {deep_link(series)}"
        )
    subject = f"SPC trend-alert digest: {len(rows)} series"
    send_mail(
        subject,
        "\n".join(lines) + "\n",
        getattr(settings, "DEFAULT_FROM_EMAIL", FROM_EMAIL_FALLBACK),
        addrs,
        fail_silently=False,
    )
    logger.info("SPC red/amber digest sent to %s (%d series)", addrs, len(rows))
    return {"enabled": True, "sent": True, "count": len(rows), "to": addrs}
