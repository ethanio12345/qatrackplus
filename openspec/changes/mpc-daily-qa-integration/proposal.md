# MPC Daily QA Integration

## Why

Varian MPC (Machine Performance Check) results are now imported into QATrack+ for
all linacs via the QCPump MPC pump (backfilled history plus a 15-minute
recurring cycle: user-level `qcpump-mpc.timer`). The suites live in six test
lists ("MPC: Beam Checks", "MPC: Geometry Checks", "MPC: Enhanced Couch
Checks", "MPC: Enhanced MLC Checks", "MPC: Collimation Devices Checks",
"MPC: Beam and Geometry Checks") with per-unit UTCs named after the list.
The daily QA reporting surface still treats MPC as deferred:

- The daily QA bundle renders the physics constancy suite only; the MPC
  deferral was a scoping decision from the original
  `daily-qa-bundle-report` design (D4), to be revisited "once MPC data
  exists". It now exists and is auto-reviewed.
- Trend/SPC surface: QATrack+'s per-test charts (`/qa/charts/`) and the generic
  `TestListInstanceSummaryReport`/`TestListInstanceDetailsReport` already cover
  any test with data — MPC appears there automatically; no code change needed.
- Due/overdue compliance reporting (`DueAndOverdueQCReport`) already covers the
  MPC UTCs because they carry the Daily frequency; no code change needed. The
  MPPG 8.b matrix is unaffected.

The only code gap is the daily bundle.

## What Changes

- **MODIFY** `daily-qa-bundle-report`: replace the "MPC / RT section deferred"
  requirement with MPC-suite inclusion. Per linac, the bundle now renders the
  current Daily Constancy UTC **plus** the unit's active MPC UTCs in one
  `TestListInstanceDetailsReport` render (constancy + MPC TLIs interleaved
  chronologically, sectioned per test list, chart links enabled). The
  "Daily QA (RTs)" list remains excluded (`resolve_rt_daily_utc` kept as a
  historical helper).
- **REUSE** (no code change, recorded for the record):
  - Charts/trend: MPC tests chart via `/qa/charts/` and appear in the TLI
    summary/details reports as data arrives.
  - Compliance: MPC UTCs (Daily frequency) flow through
    `DueAndOverdueQCReport` automatically. Note: the decommissioned units'
    (LA414/LA512) MPC UTCs are active with a Daily frequency — they will show
    as perpetually overdue once their one-shot backfill ends unless
    deactivated. Decide during ops sign-off (see tasks).
  - Monthly linac QA archive: `select_archive_utcs` picks Daily-frequency UTCs
    with data, so MPC suites enter the monthly archive as their own per-UTC
    PDFs automatically.

## Capabilities

### Modified Capabilities
- `daily-qa-bundle-report`: MPC suites join the per-linac daily bundle;
  the deferral requirement is replaced.

## Impact

- **qatrack/reports/qc/daily_bundle.py**: new `resolve_mpc_utcs(unit)`;
  `render_daily_bundle_pdf` passes `[constancy, *mpc]` UTCs to the render;
  `generate_daily_bundles` records the included MPC suites in its summary.
  `MAX_TLIS` headroom is fine (~4 lists/day x 31 days + constancy << 365).
- **qatrack/reports/tests/test_daily_bundle.py**: resolver tests, render-option
  assertions (MPC in, RT out), summary shape.
- **No schema/dependency changes; no qcluster restart needed** (render runs in
  the detached `daily_qa_bundle` management-command process).
