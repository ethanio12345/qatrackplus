"""Docs verification (change spc-engine, task 7.5): every SPC command named
in the AGENTS.md operations section must actually exist."""

import os
import re

from django.conf import settings
from django.core.management import get_commands
from django.test import TestCase


def _ops_section():
    """AGENTS.md SPC operations section, whitespace-normalised (docs wrap
    lines, so 'Periodic\\nTrends Monthly' must match like 'Periodic Trends Monthly')."""
    agents = open(os.path.join(settings.PROJECT_ROOT, "..", "AGENTS.md")).read()
    section = agents.split("## SPC engine operations")[1]
    return re.sub(r"\s+", " ", section)


class TestAgentsDocsCommands(TestCase):
    def test_every_documented_spc_command_exists(self):
        # the operations section's command table: `spc_sync_series` | ... |
        section = _ops_section().split("### Schedules")[0]
        documented = set(re.findall(r"`((?:spc|setup_spc)[a-z_]*)`", section))
        assert documented, "no SPC commands found in AGENTS.md"
        available = set(get_commands())
        shell_scripts = {
            name[:-3]
            for name in os.listdir(os.path.join(settings.PROJECT_ROOT, ".."))
            if name.endswith(".sh")
        }
        missing = {
            cmd
            for cmd in documented
            if cmd not in available and cmd not in shell_scripts
        }
        assert not missing, f"AGENTS.md documents non-existent commands: {missing}"

    def test_shadow_toggle_and_settings_documented(self):
        section = _ops_section()
        for token in (
            "SPC_ALERTS_ENABLED",
            "SPC_ALERT_EMAILS",
            "SPC_REVIEW_GROUPS",
            "SPC_NIGHTLY_BUDGET_MINUTES",
            "SPC_VERIFY_FRACTION",
            "migrate",
        ):
            assert token in section, token

    def test_schedule_crons_documented(self):
        section = _ops_section().split("### Schedules")[1]
        for name in (
            "spc_ingest",
            "spc_nightly",
            "spc_backtest_select",
            "spc_review_snapshot",
        ):
            assert name in section, name
        assert "Periodic Trends Monthly" in section
