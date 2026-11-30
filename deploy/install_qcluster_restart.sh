#!/usr/bin/env bash
#
# install_qcluster_restart.sh — QATrack+ qcluster memory-leak hygiene, one-shot.
#
# Background (2026-11-20): two qcluster managers were running side by side —
#   - supervisord (leftover from the pre-systemd era) running an orphaned
#     www-data qcluster that grew to 26 GB over ~24 days (~1 GB/day leak)
#   - systemd qatrack-qcluster.service, the intended manager (deploy_to_prod.sh
#     uses it), healthy at ~400 MB
# This script retires supervisord (its ONLY program is django-q) and installs
# a daily 02:00 restart timer for the systemd-managed cluster.
#
# Usage:  sudo bash deploy/install_qcluster_restart.sh
# Idempotent: safe to re-run; re-enabling an already-enabled timer is a no-op.

set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_UNIT="$DEPLOY_DIR/qatrack-qcluster-restart.service"
TIMER_UNIT="$DEPLOY_DIR/qatrack-qcluster-restart.timer"

log() { printf '[install] %s\n' "$*"; }

# --- 0. Preconditions -------------------------------------------------------

[[ $EUID -eq 0 ]] || { echo "ERROR: run with sudo: sudo bash $0" >&2; exit 1; }
[[ -f "$SERVICE_UNIT" && -f "$TIMER_UNIT" ]] || {
    echo "ERROR: unit files not found in $DEPLOY_DIR" >&2; exit 1; }

if ! systemctl is-active --quiet qatrack-qcluster.service; then
    echo "ERROR: qatrack-qcluster.service is not running — aborting (is the" >&2
    echo "systemd unit still the intended manager? Check 'systemctl status')." >&2
    exit 1
fi

# --- 1. Retire the leftover supervisord-managed cluster ---------------------

if systemctl is-active --quiet supervisor; then
    log "stopping supervisord (only program: django-q orphan — the 26 GB leaker)"
    systemctl stop supervisor
    log "supervisord stopped; freed memory should appear immediately"
else
    log "supervisord already stopped — skipping"
fi

if systemctl is-enabled --quiet supervisor 2>/dev/null; then
    log "disabling supervisor at boot (conf left in place at /etc/supervisor/)"
    systemctl disable supervisor
else
    log "supervisor already disabled — skipping"
fi

# --- 2. Install the daily 02:00 restart timer --------------------------------

log "installing restart units to /etc/systemd/system/"
cp "$SERVICE_UNIT" "$TIMER_UNIT" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now qatrack-qcluster-restart.timer

# --- 3. Verify ----------------------------------------------------------------

log "remaining qcluster processes:"
pgrep -a -f 'manage.py qcluster' || log "  none (unexpected — systemd unit should hold one)"
log "timer schedule:"
systemctl list-timers qatrack-qcluster-restart.timer --no-pager
log "memory now:"
free -h
log "done. Leaker retired, daily 02:00 restart armed."
