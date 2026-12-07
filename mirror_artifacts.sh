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
# Artifacts (SPC snapshots/nightly logs, report zips, QA PDFs) are produced by
# the PRODUCTION checkout — qcluster and the detached manage.py runs resolve
# default_out_dir() from /home/bchcphysics/web/qatrackplus/pdf. Mirroring the
# dev repo's pdf/ mirrored an almost-empty folder.
PROD_PDF=/home/bchcphysics/web/qatrackplus/pdf
MIRROR="/mnt/oncology_d/Physics Data/4. Software/QATrackPlus/Reports"
LOG="$REPO/pdf/mirror_artifacts.log"

mkdir -p "$MIRROR/pdf" "$MIRROR/logs" 2>/dev/null || {
  echo "$(date '+%F %T') network drive unavailable - skipped" >> "$LOG"
  exit 0
}

rsync -a --update "$PROD_PDF/" "$MIRROR/pdf/" >> "$LOG" 2>&1
rsync -a --update /home/bchcphysics/qcpump-runner/*.log "$MIRROR/logs/" >> "$LOG" 2>&1
echo "$(date '+%F %T') mirrored $(ls "$MIRROR/pdf" | wc -l) pdf-files, $(ls "$MIRROR/logs" 2>/dev/null | wc -l) logs" >> "$LOG"
