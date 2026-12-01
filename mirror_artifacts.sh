#!/bin/bash
# Mirror QATrack+ produced artifacts (PDFs, report zips, query CSVs, logs)
# to the physics data drive alongside the DB backups, so physicists can
# retrieve everything without logging into the server.
#
#   pdf/                        -> 4. Software/QATrackPlus/Reports/pdf/
#   ~/qcpump-runner/*.log       -> 4. Software/QATrackPlus/Reports/logs/
#
# Best-effort: non-fatal when the drive is unmounted. Run daily after
# backup.sh (cron: 0 4 * * *) and safe to run manually at any time.
set -uo pipefail

REPO=/home/bchcphysics/Github/qatrackplus
MIRROR="/mnt/oncology_d/Physics Data/4. Software/QATrackPlus/Reports"
LOG="$REPO/pdf/mirror_artifacts.log"

mkdir -p "$MIRROR/pdf" "$MIRROR/logs" 2>/dev/null || {
  echo "$(date '+%F %T') network drive unavailable - skipped" >> "$LOG"
  exit 0
}

rsync -a --update "$REPO/pdf/" "$MIRROR/pdf/" >> "$LOG" 2>&1
rsync -a --update /home/bchcphysics/qcpump-runner/*.log "$MIRROR/logs/" >> "$LOG" 2>&1
echo "$(date '+%F %T') mirrored $(ls "$MIRROR/pdf" | wc -l) pdf-files, $(ls "$MIRROR/logs" 2>/dev/null | wc -l) logs" >> "$LOG"
