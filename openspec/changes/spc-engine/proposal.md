# Proposal: `spc-engine` — Statistical Process Control engine for QATrack+

## Why

QA data for the linacs, imaging devices and dosimetry standards is stored but only
reactively compared against fixed tolerances. Drifts and step changes that stay inside
tolerance are invisible until a tolerance is breached, and when a value does move there
is no record of *why* (calibration, re-baseline, service) — so trend history is
repeatedly reinterpreted by hand. A persisted SPC engine turns the ≈850k numeric
results already in scope (995k in the database) into per-series control charts with
change detection, drift forecasting ("expected to breach tolerance within 7 / 30
days"), and an auditable event log that explains each detected change. MPC is the
anchor dataset (daily, σ≈0.1 %, 7 machines back to 2017), and its re-baseline history
is exactly recoverable from the machine shares (`Check.xml`), which makes automatic
event annotation possible for the first time.

## What Changes

- New Django app `qatrack/spc/` providing:
  - A **series registry**: which `(unit, test, derived_kind)` series are tracked, at
    what cadence tier, with per-series plausibility filters. Scope: MPC daily
    beam/geometry/jaw/MLC/couch metrics (all energies, LA317 TrueBeam STx included),
    MPC **individual MLC leaf** results (new import — 480 tests per Collimation
    Devices session, weekly–monthly cadence), Daily Constancy incl. DXR kV outputs,
    ExacTrac daily/weekly/monthly, CT daily/monthly/quarterly IQ, MRI daily, monthly
    linac lists (dosimetry, MLC, IGRT, mechanical, standard-PSQA), and quarterly
    Sr-90 chamber constancy. HDR excluded.
  - **Incremental detection at scale + web surfaces** (merged from
    `spc-nightly-and-web-ui`, 2026-12-02 — design D9–D11, tasks 3.9–3.16,
    6.0/6.1b/6.1c, 7.6/7.7): append-path evaluation with settle-then-freeze
    baselines, PELT `jump=10` on long series, a budgeted nightly run with a
    rolling full-history verification slice, and the first SPC web surfaces
    (`/spc/` overview + series chart + nav).
  - A **detection engine**: cleaning → segmentation (change-point detection + known
    MPC re-baseline boundaries) → Phase I baseline estimation (I-MR, σ from moving
    range, tier-aware minima, provisional baseline inheriting σ_MR after events) →
    Phase II monitoring (I-MR limits, EWMA, CUSUM, Nelson run rules) → persisted
    per-point signals and a noise-change signal.
  - An **event model**: typed, sourced, confirmable events (`mpc_rebaseline`,
    `software_upgrade`, `machine_calibration`, `planned_service`,
    `component_replaced`, `epid_calibration`, `data_error`, `unknown`). MPC
    re-baselines and software upgrades are imported automatically (Check.xml /
    UpgradeBackup scan of the VA transfer shares); external machine calibrations are
    *inferred* from detected steps (cross-referenced against monthly-QA, Down-Day and
    TLI-comment dates) and confirmed by a physicist in one click. Confirming an event
    closes the affected baseline segments, resets EWMA/CUSUM state, records the
    adjustment amount, and links to a QATrack+ `ServiceEvent`.
  - **Forecasting**: per output/constancy series, a backtest-selected ensemble of
    ARIMA (stationary and differenced-with-drift forms), Holt damped-trend ETS and
    Theil–Sen segment slope, scored by RMSE + 80 % interval score; Monte-Carlo
    crossing-time distributions for the 1 % / 2 % / 3 % levels; red/amber alert
    states (red: P(cross action level within 7 d) ≥ 0.5 or two consecutive points
    beyond it; amber: P(cross action level within 30 d) ≥ 0.5, or P(cross
    early-warning level within 7 d) ≥ 0.5, or directional EWMA/CUSUM). Forecasts
    reset on confirmed events.
  - **Reporting & review**: weekly physics review page (unexplained-steps queue with
    the one-click confirm dialog, red/amber dashboard, geometry-only cross-machine
    deviation heatmap), monthly SPC section in the trend report pack (chart rendering
    reused from `reports/qc/trend_engine.py` with event annotations, plus the
    period's event/adjustment ledger), and notification emails gated by
    `SPC_ALERTS_ENABLED`.
  - **No-leak guarantee**: the new leaf test list is excluded from the daily QA
    bundle, the monthly archive selection, trend/compliance scope and due/overdue
    reporting, pinned by regression tests.
- External: `~/qcpump-runner/run_mpc_pump.py` gains a leaf-including pump subclass
  restricted to Collimation Devices sessions (individual leaves are currently excluded
  by QCPump's `EXCLUDED_TESTS`, and QCPump has no empty-payload guard).
- Management commands `spc_sync_series`, `spc_ingest`, `spc_backfill`,
  `spc_scan_mpc_checkxml`, `spc_run_nightly` (nightly contract), `spc_recompute_all`
  (manual full-history alignment), `spc_nightly` (5.5: nightly + forecasts),
  `spc_validate`, `setup_mpc_leaves`,
  `setup_spc_schedules`; django-q schedules (15-min ingest, nightly engine pass,
  weekly backtest selection, weekly review, monthly SPC section) reusing the
  established detached-spawn pattern (60 s qcluster timeout).

## Capabilities

### New Capabilities

- `spc-series-scope`: which series are tracked, series identity (incl. derived
  series) across list migrations, plausibility filters, individual-leaf import, DXR
  kV inclusion, and the guarantee that new lists do not alter existing reports.
- `spc-detection`: cleaning, segmentation, tier-aware Phase I/II baselines with
  provisional baselines after events, control-chart rules, noise-change detection,
  persisted signal states.
- `spc-events`: event types and sources, Check.xml / UpgradeBackup scanning,
  candidate-step inference, confirmation workflow and its effects on
  segments/signals/forecasts, undo.
- `spc-forecasting`: ensemble fitting, backtest selection, crossing-time
  distributions, red/amber rules, event resets.
- `spc-reporting`: weekly review page and confirmation UX, monthly trend-pack SPC
  section, notifications, fleet deviation heatmap (geometry metrics only).

### Modified Capabilities

- (none — existing capability specs are untouched. This holds *because* the leaf UTCs
  use a non-canonical frequency ("Other") with `auto_schedule=False`, keeping them out
  of the archive selection rule, and the SPC PDF section goes into the trend report
  pack rather than the archive. If either decision changes, `linac-qa-archive` /
  `qa-suite-selection` require MODIFIED deltas.)

## Scope

MPC daily (all energies) + individual leaves; Daily Constancy incl. DXR kV outputs;
ExacTrac daily/weekly/monthly (LA317); CT daily/monthly/quarterly; MRI daily; monthly
linac Dosimetry/MLC/IGRT/Mechanical/Standard-PSQA; quarterly Sr-90 chamber constancy.
LA414/LA512 history retained for validation; no alerts.

## Non-goals

- No HDR QA; no image-level analysis (280-point profiles are consumed via their
  derived summaries: flatness/symmetry/penumbra).
- No automated tolerance setting: tolerances always come from QATrack+ `Tolerance`
  objects; the engine never writes clinical tolerances.
- No writes to the VA shares or the myQA SQL Server (read-only, per project rules).
- No change to existing archived reports or the daily bundle (legacy rendering stays
  byte-identical; chart reuse from `trend_engine` is opt-in annotated only).
- No LSTM/deep-learning forecasting in this change (candidate for a later comparison).
- SPC does **not** inherit `reports/qc/scope.py` exclusions: LA317 (TrueBeam STx +
  ExacTrac) and `5.Tmt.ET*` lists are in SPC scope; that exclusion stays specific to
  trend/compliance reports.

## Risks

- **Alert fatigue** from over-sensitive change detection → PELT penalty tuned during
  shadow mode; per-series override; the false-alarm acceptance target (<1
  candidate/machine-month on stable series) is defined on change-point candidates and
  red/amber states, not raw rule signals.
- **Inferred "calibrations" that are faults** → labelling is explicit; `unknown`
  persists and escalates if unexplained > 2 weeks; three-way consistency (MPC step vs
  re-baseline flag vs monthly IC) shown in the dialog.
- **MPC output drift conflates machine and EPID panel drift** → Daily Constancy and
  monthly IC charted alongside; crossing table framed as "MPC-relative"; IC anchor
  overlaid.
- **Mixed-scale monthly IC values corrupt baselines** → per-unit/era scale detection
  at ingest; unresolvable scales filtered and surfaced for a data fix.
- **New lists leak into existing reports** → non-canonical frequency +
  `auto_schedule=False` + regression tests across every selection rule.
- **External runner drift** (leaf import outside repo) → minimal override, backup,
  QCPump-upgrade re-apply documented.
- **New dependencies on prod venv** → pinned (`statsmodels<0.15`, `ruptures<2`),
  numpy-1.x compatible, deployed via `uv sync`.

## Impact

- **Code**: new `qatrack/spc/` app (models, engine, services, views, tasks,
  management commands); small integration points in `qatrack/reports/qc/` (render
  reuse) and emails; `qatrack/service_log/` used for confirmed events (`ServiceEvent`;
  ServiceType/UnitServiceArea rows seeded once); URL/admin registration; migrations.
  External: `~/qcpump-runner/`.
- **Data**: new tables (`SpcSeries`, `SpcPoint`, `SpcSegment`, `SpcEvent`,
  `SpcSignal`, `SpcForecast`, `FleetStat`); a new shared `MPC Leaf Checks:
  Collimation Devices` TestList (480 tests) receiving ~0.4–4.3k TestInstances per
  machine per month via QCPump. In-scope backfill (actual 2026-12-02 census +
  alignment pass): 775,892 in-scope numeric TestInstances over 8,122 series
  (809,520 SpcPoint rows incl. leaf series; 167,202 filtered = 104,371
  physical-range + 62,831 Hampel; 9,203 segments; 314,323 signals) — vs the ≈848k
  estimate; the delta is the Yearly/6M scope prune (2.1b).
- **Dependencies**: `statsmodels` (ARIMA/ETS), `ruptures` (change-point detection);
  matplotlib/numpy already present (numpy pinned <2.0; statsmodels brings scipy for
  Theil–Sen).
- **Systems**: nightly/heavy jobs follow the detached-spawn pattern (qcluster 60 s
  timeout); VA share scans are read-only and incremental (~1 min/machine full,
  seconds incremental); DB writes only to the new SPC tables (+ leaf TestInstances
  via QCPump).
- **Operational**: silent "shadow mode" for 4–6 weeks before alerts are enabled.

## Test Strategy

- Unit tests for chart math against published reference values (I-MR constants,
  EWMA/CUSUM ARLs, Nelson rules) and for cleaning/segmentation on synthetic
  drift/step series; tier-aware minima and provisional-baseline behaviour.
- No-leak regression tests: leaf lists absent from `resolve_mpc_utcs`,
  `select_archive_utcs`, `due_overdue_rows`, `daily_constancy_utcs`, `periodic_utcs`.
- Retrospective validation: Check.xml re-baseline dates as positive controls; known
  episodes (Outback 6X output breaches, LA524 action breaches, LA512/LA414 outliers)
  flagged/filtered; false-alarm rate on candidates and alert states < 1 per
  machine-month on stable geometry series.
- Forecast backtest harness (rolling origin, 5/20-day horizons, RMSE + interval
  score) reported per method.
- Django tests for models, ingestion, event confirmation effects, undo, permissions,
  and report rendering; full suite via `uv run pytest -m "not selenium"`.
