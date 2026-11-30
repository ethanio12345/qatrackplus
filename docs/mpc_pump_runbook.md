# MPC → QATrack+ pump runbook

Varian MPC results flow into QATrack+ via off-the-shelf QCPump (`QATrackMPCPump`)
running headless on this server. This runbook covers daily operation, failure
modes, backfills, and the LA512 archive converter.

## Architecture

```
<machine shares>                       ~/.config/qcpump/pumps/MPC_*/config.json
  /mnt/va_transfer_ro/<M>/TDS/   ──┐
  (CST, LA2, LA3, LA4, LA5,      ──┼──> run_mpc_pump.py (flock /tmp/qcpump-mpc.lock)
   OBK, RFT)                     ──┘          │ HTTP API (token auth)
                                              ▼
~/mpc_archive_csv/LA512/TDS  ──────┘    QATrack+ (UTC = list name, serial routing)
  (converter output, one-shot)
```

- **7 pump configs**: MPC_CST, MPC_LA2, MPC_LA3, MPC_LA4 (inactive/one-shot),
  MPC_LA5, MPC_OBK, MPC_RFT. QCPump enforces unique *names* only, so duplicate
  pump types are fine. The 2024-vintage attempt configs live in
  `~/.config/qcpump/pumps_attic/` (dead API URL — do not reactivate).
- **Tolerances** were derived per machine from each machine's own `Results.csv`
  `Threshold` column (action = threshold, warn = 75 %) by `setup_mpc_tests`.
  Audited uniform across machines (0 deviations).
- **Pass/fail semantics**: MPC metrics are changes relative to the machine's
  own baseline, so every MPC UTI carries a shared zero Reference
  ("MPC baseline (0)"). `TestInstance.calculate_pass_fail` needs reference AND
  tolerance — without the reference every row evaluated as `no_tol` and the
  thresholds were never applied (fixed 2026-11-30; ~292k historical rows
  recomputed: 285k ok, 13k action, 5.5k tolerance).
- **Review flow**: ok / tolerance / not_done auto-approve (Default
  AutoReviewRuleSet). **Action-level results stay Unreviewed** for physics —
  that is the intended daily workflow signal. Historical action rows imported
  before the reference fix remain Approved (visible via pass_fail color).
  Note the pump's "include comment" config stays OFF — comments block
  auto-review by design.
- **Lists** (one per template family): `MPC: Beam Checks`, `MPC: Geometry
  Checks`, `MPC: Enhanced Couch Checks`, `MPC: Enhanced MLC Checks`,
  `MPC: Collimation Devices Checks`, `MPC: Beam and Geometry Checks` (pre-2018
  short-name files). UTC names equal list names verbatim — the pump looks the
  UTC up by exact (name, unit) and requires exactly one match.
- **Lists are per template family and shared across units**: tests for other
  units' beams are autoskipped (`skipped=True, not_done → Approved`), so daily
  TLIs always fully fill. All MPC tests carry the Default AutoReviewRuleSet, so
  passing TLIs auto-review.
- **kV filter checks are DXR-only** — not part of the linac MPC flow; scoped via
  `condition_unit_allowlists` in `myqa_centre_config.yaml` for the myQA side.

## Daily operation

- User systemd timer `qcpump-mpc.timer` (OnCalendar `*:0/15`) →
  `qcpump-mpc.service` → `~/qcpump-runner/run_mpc_pump.py`. Linger is on, so it
  runs logged out.
- Mutual exclusion: the runner holds `/tmp/qcpump-mpc.lock`; a cycle firing
  during a backfill logs "Another qcpump-mpc run is active; exiting" and exits 0.
- Logs: `journalctl --user -u qcpump-mpc` (cycles) and
  `~/qcpump-runner/logs/` (backfills).
- Config history-days = 2 for recurring pumps. The pump dedups via `user_key`
  (`QCPump/MPC/<serial>/<date>/<check-type>`), so re-scans are harmless.

## Failure modes

| Symptom | Cause | Action |
|---|---|---|
| `No QATrack+ Unit found with Serial Number X` | unit serial mismatch | fix `units_unit.serial_number` (pump routes by it); serials: CST 2361, LA2 6406, LA3 2972, LA414 1733, LA512 1182, LA524 6713, OBK 2362, RFT 7686 |
| `Skipping unparsable MPC results file` | stray/non-MPC CSV in share (expected; e.g. KVSCheckTemplate dirs) | none — defensive skip, logged |
| Cycle finds nothing for a machine | share unmounted | check `mount | grep va_transfer_ro`; remount, next cycle catches up (history-days window permitting) |
| TLIs land unreviewed | a Test lost its AutoReviewRuleSet | re-run `setup_mpc_tests --apply` (idempotent stamping) |
| Pump "No UTC for unit" | UTC missing/renamed | UTC name must equal list name verbatim; re-run `setup_mpc_tests --apply` |
| Whole cycle fails | API down / token expired | check `http://localhost:8081/qatrack/api/` + token in pump configs |

## Backfill / re-backfill

```bash
cd ~/qcpump-runner
./generate_mpc_configs.py 4000          # widen history window (or use --history-days)
nohup ~/venvs/qcpump/bin/python -u run_mpc_pump.py --history-days 4000 \
    > logs/backfill_$(date +%F).log 2>&1 &
./generate_mpc_configs.py 2             # reset recurring window afterwards
```

- `--pumps MPC_LA4` + `--history-days` runs inactive/one-shot pumps too.
- API throttle is 0.2 s → ~13 TLIs/min; a full-centre backfill takes hours.
- Verification after a backfill: TLI counts per unit, dedup (a re-run adds
  nothing), pass/fail vs MPC's own `Evaluation Result` column, reviewed status.

## LA512 xlsx archive converter

LA512 (SN1182, decommissioned) has **no TDS share** — its history exists only
as xlsx exports in `va_transfer_physics_qa/05 LA5/MPC/`
(`Results_SN<sn>_<YYYYMMDD>-<HH>_<MM>.xlsx`, sheets per beam/check, bare metric
names, unreliable `Reference Date` — always use the filename date).

```bash
cd ~/Github/qatrackplus
uv run python ~/mpc_audit/convert_mpc_xlsx.py            # SN1182 -> ~/mpc_archive_csv/LA512
uv run python ~/mpc_audit/convert_mpc_xlsx.py --limit 3  # smoke test
uv run python manage.py setup_mpc_tests --apply --machines LA512
~/venvs/qcpump/bin/python ~/qcpump-runner/run_mpc_pump.py \
    --pumps MPC_LA512 --history-days 4000                # config added via generate_mpc_configs.py
```

- The converter writes TDS-style `NDS-WKS-SN<sn>-<date>-NNNN-<Template>`
  trees with thresholds from `~/mpc_audit/reference_thresholds.json` (live-share
  inventory; uniform across machines). Unmatched row names are logged, never
  dropped.
- Sheet mapping: beam sheets → `BeamCheckTemplate<sheet>`; `6xMVkV` → plain
  `GeometryCheckTemplate6xMVkV` + `...EnhancedCouch` (the sheet is a merged
  export); `6x_MLC` → `CollimationDevicesCheckTemplate6x`; `6x_MLC (TB3)` is a
  strict subset of `6x_MLC` and is skipped.
- SN6713 (LA524) files duplicate the live LA5 TDS feed — skipped by default
  (`--sn SN6713` to include; user_key dedup makes overlap harmless).
- Era differences mean `setup_mpc_tests --apply` may create new tests (e.g.
  6HDTSE beams, older MLC summary rows) — expected; re-check the plan output.

## Machine dispositions (decided 2026-10-30)

| Machine | Clinical status | Pump | MPC UTCs |
|---|---|---|---|
| LA2, LA3, LA524, OBK, RFT | active | recurring (15 min) | Daily frequency, auto-scheduled (due/overdue applies) |
| Coast (CST) | **decommissioned clinically, kept for research** | recurring — keep filling | `auto_schedule=false`, `due_date=None` — **no overdue notices** |
| LA414 | decommissioned | one-shot (done) | `auto_schedule=false` — no overdue notices |
| LA512 | decommissioned | one-shot from xlsx archive | `auto_schedule=false` — no overdue notices |

The `auto_schedule: false` flag lives in `mpc_device_map.yaml` per machine and
is enforced by `setup_mpc_tests` on every run (including clearing any existing
due date), so re-runs can't silently re-enable scheduling. CST's MPC data stop
(2026-10-16) is consistent with its clinical decommissioning; if research use
runs MPC again, the pump picks it up on the next cycle and the data imports as
usual — it just never shows as due/overdue.
