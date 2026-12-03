"""SPC django-q entry points (change spc-engine, tasks 5.5 + 7.4).

qcluster kills tasks at 60 s (established constraint), so every heavy SPC job
runs as a DETACHED ``manage.py`` child: the entry point spawns and returns
immediately (mirrors ``qatrack.qa.tasks.run_setup_myqa_tests``). Schedules
themselves are registered idempotently by ``setup_spc_schedules`` (task 7.4):
``spc_ingest`` every 15 min, ``spc_nightly`` 01:00, weekly backtest selection,
weekly review snapshot Mon 06:30, monthly SPC section after the archive.
"""

import logging
import os
import subprocess
import sys

from django.conf import settings

logger = logging.getLogger("qatrack")


def _spawn_detached(command, log_name):
    """Spawn ``manage.py <command>`` detached; returns immediately."""
    from qatrack.reports.qa_archive import default_out_dir

    manage = os.path.join(settings.PROJECT_ROOT, "..", "manage.py")
    log_path = os.path.join(default_out_dir(), log_name)
    log_f = open(log_path, "ab")
    try:
        subprocess.Popen(
            [sys.executable, manage, command],
            stdout=log_f,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    finally:
        log_f.close()
    logger.info("Spawned detached: %s (log: %s)", command, log_path)
    return {"spawned": True, "command": command, "log": log_path}


def run_spc_ingest(META=None):
    """15-min ingest tick: watermark-polling append-path ingest."""
    return _spawn_detached("spc_ingest", "spc_ingest.log")


def run_spc_nightly(META=None):
    """Nightly SPC engine pass (task 5.5): ingest + verification slice +
    forecast refresh + fleet stats + share scan, detached."""
    return _spawn_detached("spc_nightly", "spc_nightly.log")


def run_spc_backtest_select(META=None):
    """Weekly FULL backtest + model re-selection (task 7.4): the nightly
    refresh is a cheap no-op while a selection stays valid for its segment;
    this forced pass re-runs the backtest table for every eligible series."""
    return _spawn_detached("spc_backtest_select", "spc_backtest_select.log")


def run_spc_review_snapshot(META=None):
    """Weekly review snapshot (task 7.4, Mon 06:30): renders the review page
    to pdf/ where the 04:00 mirror_artifacts.sh cron carries it to the drive."""
    return _spawn_detached("spc_review_snapshot", "spc_review_snapshot.log")
