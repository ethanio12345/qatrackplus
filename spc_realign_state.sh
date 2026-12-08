#!/bin/bash
# 3.17 re-alignment: full recompute under the revised sigma basis
set -uo pipefail
cd /home/bchcphysics/Github/qatrackplus
LOG=pdf/spc_realign.log
{ date "%F %T realign (3.17 sigma basis) started"; uv run python manage.py spc_recompute_all; date "%F %T realign complete"; } >> "$LOG" 2>&1
