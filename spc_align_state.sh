#!/bin/bash
# One-off SPC state alignment (fix round 2026-12-02 + task 7.7):
# 1. finish point ingestion under --no-recompute (idempotent, fast)
# 2. full recompute pass of every enabled series under CURRENT engine
#    semantics (settle-then-freeze, jump=10, scoped event boundaries,
#    diff-limited writes)
set -uo pipefail
cd /home/bchcphysics/Github/qatrackplus
LOG=pdf/spc_align.log
echo "$(date '+%F %T') alignment started" >> "$LOG"
uv run python manage.py spc_backfill --apply --no-recompute >> "$LOG" 2>&1
echo "$(date '+%F %T') ingestion complete; recompute pass starting" >> "$LOG"
uv run python manage.py spc_recompute_all >> "$LOG" 2>&1
echo "$(date '+%F %T') alignment complete" >> "$LOG"
