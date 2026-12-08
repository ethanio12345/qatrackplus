# Design: `spc-engine`

## Context

QATrack+ already holds the measurement history — 995k numeric TestInstances (36.7k
TLIs), of which ≈848k are in SPC scope (MPC ≈563k across the Beam/Couch/Geometry/
Collimation lists, Daily Constancy ≈238k, plus monthly, imaging and chamber lists) —
the tolerances (per-UTI `Tolerance` snapshots) and the review/notification
infrastructure. A first-generation trend engine (`qatrack/reports/qc/trend_engine.py`)
renders I-chart z-flags, CUSUM and OLS drift per report run, but keeps no state
between runs, uses a rolling 60-point baseline that adapts to (and therefore hides)
drift, and has no event concept.

Key empirical facts that shaped this design (measured on production data,
Nov–Dec 2026):

- Within-segment MPC noise is tiny: moving-range σ ≈ 0.08–0.2 % for beam output,
  0.006–0.05 mm/° for geometry — while global σ is 2–9× larger. **The dominant signal
  is step changes in the segment mean, not point scatter.** 6X output history is 13.6k
  points fleet-wide (LA317 2.7k — the "n ≤ ~2.7k" bound for PELT).
- MPC sessions record `BaselineDateTime` / `BaselineUUID` / `IsBaseline` in
  `Check.xml` on the VA transfer shares for every machine back to 2017 (verified
  across all 7 shares; ~1 min/machine to scan fully with 32 threads). Re-baselines
  are therefore *exactly* recoverable. External machine calibrations are recorded
  nowhere and must be inferred.
- The shares contain no service-event record for the TrueBeams (census complete);
  QATrack+'s `service_log` tables are empty (5 rows, 2020; 0 faults).
- Individual MLC leaf rows exist **only** in Collimation Devices sessions
  (`Results.csv`: 360 leaf rows = 3 MLC positions × 2 banks × 60 leaves, plus 120
  backlash rows). Cadence is weekly–monthly and machine-dependent (CST 128 sessions/
  42 mo, OBK 104/44, LA3 76/36, LA5 21/24, RFT 50/5.3) — never daily. QCPump
  hard-excludes the rows and its upload path has no empty-payload guard.
- Existing report selection rules are structural: the daily bundle resolves UTCs by
  `name__istartswith "MPC: "`; the monthly archive selects active UTCs on linac units
  with canonical frequencies and data in-window (it already selects all 20 MPC UTCs);
  compliance due/overdue keys on `due_date` (set when `auto_schedule=True`). Any new
  test list must be deliberately kept out of all of these.
- Data quality hazards exist: MPC output changes of 83 %/16 %/−14 % (setup errors),
  Daily Constancy values of 1.01 and 499.96, monthly IC "Output" stored in mixed
  scales (0.04 → 26,096), symmetry stored as a ratio (~101 %), one 99999 ExacTrac
  reconstructor error.
- Constraints: qcluster kills tasks at 60 s (established pattern: entry points spawn
  `manage.py` detached); dev and prod repos share the production Postgres DB; the
  `readonly` DB alias exists for heavy reads; QCPump runs headless every 15 min from
  `~/qcpump-runner/run_mpc_pump.py`; the myQA import creates TestInstances with
  `bulk_create`, which does **not** fire `post_save` — ingestion cannot rely on
  signals.

## Goals / Non-Goals

**Goals:**

- Persisted, incremental SPC state (points, segments, baselines, signals, events,
  forecasts) so charts and alerts are consistent between runs and auditable.
- Detection tuned to this data: change-point segmentation first, I-MR/EWMA/CUSUM
  within segments, tier-aware parameters, and no monitoring blackout after events.
- Effortless event confirmation (the "how do I say yes" requirement): every alert
  surface deep-links into one pre-filled dialog.
- Honest forecasting: ensemble + backtest selection, simulated crossing-time
  distributions, red/amber states as agreed.
- Zero behavioural change to existing reports (byte-identical legacy rendering; new
  lists invisible to every existing selection rule).
- Shadow mode for 4–6 weeks before any email is sent.

**Non-Goals:** see proposal (no HDR, no image analysis, no tolerance writes, no
share/myQA writes, no deep learning, trend/compliance Ethos exclusion not inherited
by SPC).

## Decisions

### D1. New app `qatrack/spc/` rather than extending `reports/qc/`

SPC is stateful infrastructure (models + engine + UX), not a report. `reports/qc`
keeps its renderers; `spc` owns state and computation, and reports *consume* it.
*Alternative:* grow `trend_engine.py` — rejected: report-scoped recomputation cannot
support persistent segments/events/alerts, and mixing would entangle rendering with
state.

### D2. Data model

- `SpcSeries` — identity **(unit, test, derived_kind)** with `derived_kind ∈ {raw,
  bank_residual, deviation}`; `test` is null for derived series (which carry their
  source definition instead). Energy is a *derived grouping attribute* parsed from
  the test name, not part of identity. Fields: tier (daily/weekly/monthly/quarterly),
  enabled, plausibility config, forecast levels config, forecast_eligible,
  fleet_eligible, `last_watermark`.
- `SpcPoint` — series FK, nullable test_instance FK, work_completed, value_raw,
  value_clean, filtered + filter_reason, segment FK, EWMA/CUSUM state columns.
  Indexed on (series, work_completed). Filtered rows are retained, never deleted.
- `SpcSegment` — series FK, valid_from/to, source (initial / event / change-point /
  manual), centre, sigma_mr, n_points, status (provisional/confirmed/retired).
- `SpcEvent` — unit FK, date, type (`mpc_rebaseline`, `software_upgrade`,
  `machine_calibration`, `planned_service`, `component_replaced`,
  `epid_calibration`, `data_error`, `unknown`), source (`check_xml`,
  `upgrade_backup`, `inferred`, `manual`), status (candidate/confirmed/rejected/
  void), confirmed_by/at, adjustment_amount, note, M2M affected series, optional FK
  to `service_log.ServiceEvent`, voided_at.
- `SpcSignal` — series FK, point FK, per-rule outcomes (JSON, stored only when
  non-ok), status (ok/warn/action), timestamp.
- `SpcForecast` — series FK, as_of, method selection + backtest scores (JSON),
  per-level P(7d)/P(30d)/median/5th-percentile, alert state (ok/amber/red),
  simulation seed.
- `FleetStat` — metric family, date, fleet median, MAD, per-machine deviations.

Identity is (unit, test, derived_kind), not (unit, UTC) — the myQA import shares
`Test` objects across lists, so series survive the list migrations already observed
(Chamber Q → Quarterly, CT physics → RTs, Oct-2024 monthly list rename).

### D3. Detection pipeline

clean → segment → baseline → monitor; **incremental by watermark polling** — a
15-min `spc_ingest` schedule selects TestInstances newer than each series'
`last_watermark` (numeric, `skipped=False`) and appends/evaluates; the nightly
run is NOT a full re-segment sweep any more (superseded by D10: append-path
pass + rolling verification slice — see `spc-nightly-operations`);
`spc_backfill` handles corrections. Django signals are not used (the myQA
import's `bulk_create` bypasses `post_save`; polling covers API, manual and
bulk paths uniformly).

- **Cleaning (ordered):** per-series physical-range filter *before* segmentation
  (cheap, unambiguous); robust Hampel filter (window 21, 3·MAD) *within* segments
  only — a window straddling a genuine step flags the short side as outliers and
  would erase the very change points detection exists for.
- **Segmentation:** `ruptures` PELT ("rbf") on the cleaned series *within*
  event-known boundaries, with tier-aware `min_size` (daily 10, weekly 6, monthly 5,
  quarterly 4). Event-known boundaries always win over statistical ones; detected
  change points become boundaries and spawn candidate events. Cost is bounded by
  the `jump` approximation (D9): series > 300 points search with `jump=10`; the
  setting derives from the series length and is passed explicitly so tail and
  full paths always search identically. Segments whose first point starts at a
  known event carry `source=event` + the event FK (visible provenance); a VOIDED
  event releases its segment-sourced constraint so undo merges the history.
- **Baseline (Phase I):** centre = segment median; **σ = standard deviation of
  the segment's first settling-window clean points (ddof=1), limits = centre ±
  3.0·σ** (plain three-sigma on a directly estimated spread); full limits from
  the tier floor
  (daily 10, weekly 6, monthly 5, quarterly 4 clean points); the estimation
  window freezes at the settle count (D10).
  **Revised by task 3.17 (2026-12-03), superseding the original published
  I-MR basis (MR̄/1.128, limits 2.66·σ):** production MPC daily data is
  autocorrelated within an era (lag-1 r ≈ 0.5–0.6), so real within-era spread
  is 1.5–1.9× the MR-based short-term σ — the iid-assuming I-MR limits put
  26 % of settled points "beyond limits" (~2.5 % sampled under the std basis,
  beamgroup 25.3 % → 3.7 %) and misscaled EWMA/CUSUM identically. σ choice is
  config-independent of tier; ~35 % of the far-out (beyond 4σ_MR) points stay
  flagged, Hampel keeps gross-outlier duty, and EWMA/CUSUM constants are in σ
  units so they rescale consistently. **Provisional
  baseline:** at any boundary, monitoring resumes on the first post-boundary point
  against centre = last clean pre-boundary value with σ inherited from the previous
  segment (status provisional); the centre is re-estimated after 5 (daily) / 3
  (weekly, monthly) / 2 (quarterly) clean points and full Phase I re-baselining
  happens at the tier floor. This preserves the agreed "carry σ" behaviour and
  avoids a 5-day–15-month blackout after every calibration (worst case: quarterly
  chamber series). Segments below the tier floor *without* a predecessor report
  "insufficient".
- **Monitor (Phase II):** 3σ I-chart breach (limits centre ± 3.0·σ, std basis),
  EWMA (λ=0.2,
  L=2.86 — Sanghangthum's daily-QA choice), two-sided CUSUM (k=0.5, h=5, reusing the
  existing scheme), Nelson rules 1–4. All evaluated per point, stored per point.
- **Noise change:** when a new segment's sigma differs from the previous segment's by
  more than 50 %, raise a "process noise changed" signal, distinct from centre-shift
  signals. The segment tail also carries a within-segment monitor (last-20-point
  standard deviation vs the frozen baseline sigma, >50 %) for subtle variance-only
  drift inside a segment
  PELT cannot split (C2).

*Alternative:* Bayesian online change-point detection — rejected for opacity; PELT +
events is explainable to physicists.

### D4. Events: import, inference, confirmation

- **Import:** `spc_scan_mpc_checkxml` walks each machine's `MPCChecks` for new dirs
  (state file per share; seconds incremental; ThreadPool 32 for full scans), parses
  `Check.xml` (utf-8-sig), creates `mpc_rebaseline` on baseline-UUID/datetime
  transitions or `IsBaseline=true` (linked to the template family and unit); also
  scans for `UpgradeBackup_*.zip` names — **real shares keep them in `MPC/Checks/`
  (not only `MPC/Archive/`)** — for `software_upgrade`. Runs in
  `spc_nightly` and can be invoked from the pump runner cycle. Strictly read-only on
  the shares.
- **Scoping (fix round A3/A2, 2026-12-02):** a re-baseline of ONE template family is
  NOT machine-wide. `services/event_scoping.py` maps the imported event's
  `check_type` to the affected series at creation: Beam → `beamgroup_*` at that
  energy; Geometry → `isocentergroup_*` + `gantrygroup_*` (+ `couchgroup_*` for
  EnhancedCouch variants); EnhancedMLC/Collimation → `collimationgroup_*` + leaf
  `collimationdevicesgroup_*`; couch → `couchgroup_*`; unknown template → every
  MPC-family series of the unit (safe superset, never non-MPC series). Energy
  tokens normalise (`6xFFF` template → `6fff` series energy). The machine-wide
  rule (empty `affected_series` = all series of the unit) applies ONLY to
  imported sources (check_xml/upgrade_backup, e.g. the 6 software upgrades);
  inferred/manual events with an empty M2M apply to NOTHING, and the confirm
  dialog refuses a zero-tick confirm.
- **Inference:** any detected change-point not covered by an imported event creates a
  `candidate` event; coincidence scan looks ±2 days for monthly-dosimetry TLIs,
  Down Day TLIs, and TLI comments, and ranks candidates so likely calibrations
  surface first.
- **Confirmation UX (the "easy yes"):** one Django view + dialog reachable from all
  surfaces (weekly review row, chart page marker, notification email deep link).
  Pre-filled: date, unit, affected series (pre-ticked), suggested magnitude
  (segment-median delta), note. Submit creates/updates the `SpcEvent`, closes ticked
  segments, resets signal state, records the adjustment amount, creates/links a
  `service_log.ServiceEvent` (ServiceType "Calibration" / "Planned service" /
  "Component replaced" and UnitServiceArea rows seeded once), resolves alarms, and
  recomputes forecasts for affected series.
- **data_error** excludes instances WITHOUT creating a boundary by nulling
  `value_clean` (the `filtered` flag alone excludes nothing — the recompute driver
  reads `value_clean` only; undo restores `value_clean = value_raw`); **undo**
  voids the event (audit trail kept: `voided_by`/`voided_at`; the linked ServiceEvent is
  voided, not deleted), releases the event-sourced segment boundary so the
  segments merge, recomputes. Only candidate events can be relabelled (a
  confirmed event's applied effects must not be silently retyped). Manual entry
  is allowed for arbitrary past dates; every operation is audited (who/when).
*Alternative:* free-text annotations only — rejected: no machine-readable effect on
segments/signals.

### D5. Forecasting

Candidates fitted on the current segment: **ARIMA(p, d, q)+drift with d ∈ {0, 1}
selected by AIC within each d (p, q ≤ 2)** — the d=1 family is the Zwan benchmark;
the d=0 candidate keeps intervals honest on stationary segments (a d=1-only ensemble
assigns a zero-drift series sitting 10σ from the 1 % level P(cross ≤ 30 d) ≈ 7 %,
which would defeat the "no crossing forecast" rule) — plus **Holt damped ETS** and a
**Theil–Sen segment slope**. Selection by rolling-origin backtest at 5 and 20
working-day horizons, scored by RMSE **plus the 80 % interval score (Winkler)** —
interval coverage alone rewards over-wide bands; ties favour the simpler method.
Selection runs **weekly and on segment change** (≈10⁵ fits will not fit a nightly
budget); nightly work is refit-selected-model + Monte-Carlo re-simulation (10,000
seeded paths × 90 days, seed stored) → per-level P(≤7 d), P(≤30 d), median and
5th-percentile dates. Working-day horizons map to calendar dates using weekdays
(holiday calendar pluggable). Red/amber exactly as specified in `spc-forecasting`.
Leaf and geometry series are not forecast; forecastable = output/constancy/dose-type
series flagged in `SpcSeries`.

### D6. Leaf import

New shared TestList **`MPC Leaf Checks: Collimation Devices`** — 480 tests (leaf
positions across three MLC positions × two banks × 60 leaves + 120 backlash-leaf
values), tolerances read per-row from the Results.csv `Threshold` column (as
`setup_mpc_tests` does), created by an idempotent in-repo management command
(`setup_mpc_leaves`, mirroring `setup_mpc_tests` conventions including verbatim slug
ports). The name deliberately **does not** start with `MPC: ` so `resolve_mpc_utcs`
(daily bundle) cannot pick it up. The leaf UTCs get **frequency "Other"**
(non-canonical → excluded by the archive selection rule by design) and
**`auto_schedule=False`** (no due date → absent from compliance due/overdue).
Regression tests assert absence from all five selection rules.

Runner side (external, backed up first): a `LeafOnlyMPCPump(QATrackMPCPump)` subclass
in `~/qcpump-runner/run_mpc_pump.py` overriding `include_test` (leaf rows only),
`id_for_record` (`"QCPump/MPC/%s/%s/%s/leaves"` — avoids dedup collision with the
aggregate instance), and **filtering records to Collimation Devices sessions** —
QCPump's upload path has no empty-payload guard, so without the record filter it
would post a valueless TLI for every daily Beam/Geometry/Couch session. One extra
config per machine (`MPC_LEAF_<M>`, same `tds directory`); the runner selects the
subclass by name prefix. Volume ≈ 0.4–4.3k TestInstances/machine/month; leaves
accrue from deployment (a historical leaf backfill from the shares remains possible
and is deferred).

### D7. Reporting and alerting

Weekly review = one Django page gated on `SPC_REVIEW_GROUPS` (default `Physicist` +
`Admin`): red/amber table, ranked unexplained candidates with coincidences,
noise-changed list, filtered-value summary, fleet heatmap (geometry-only; robust
median/MAD across active TrueBeams — six machines, so presented as ranking rather
than significance). Monthly SPC section = a new section builder consumed by the
**trend report pack** (`trend_reports.generate_trend_reports` +
`reports/qc/render.py`) — not the archive's `TestListInstanceDetailsReport` path:
per machine, red/amber summary, annotated charts (`trend_engine` PNG rendering with
an opt-in event-annotation parameter; legacy call sites unchanged, keeping archived
reports byte-identical), crossing tables, and the period's **event/adjustment
ledger**. Non-linac series (CT/MRI/chamber/DXR) are surfaced through the weekly
review and chart views. SPC scope is **independent of `reports/qc/scope.py`** (whose
LA317 / `5.Tmt.ET*` exclusion is trend/compliance-specific). Emails via a small
`spc/notifications.py` (extend the `notifications` app only if trivial), gated by
`SPC_ALERTS_ENABLED` (default False → shadow mode).

### D8. Performance & scheduling

> **Superseded in part by D9/D10 (merged `spc-nightly-and-web-ui`, 2026-12-02):** the
> "nightly full re-segment sweep" below is replaced by the append-path + verification
> slice contract (D9/D10), and PELT cost is now bounded by `jump=10` on long series.
> The schedule registration and detached-spawn pattern here still stand.

Incremental per-point evaluation is O(1) per series (EWMA/CUSUM recursions). Heavy
work runs in one detached nightly `manage.py spc_nightly` (full ingest, re-segment,
forecast refresh, fleet stats, share scan, review snapshot) writing only to SPC
tables; qcluster entry points return immediately (established `_run_detached`
pattern). Volumes: 848k in-scope points; PELT is O(n) per series (n ≤ ~2.7k); the
weekly backtest is the only expensive step (≈10⁵ fits, run detached, minutes to ~1 h).
`SpcPoint`/`SpcSignal` rows are lean (JSON only when non-ok) and indexed on (series,
work_completed). django-q schedules created idempotently by `setup_spc_schedules`:
`spc_ingest` (every 15 min), `spc_nightly` (01:00), backtest selection (weekly),
weekly review snapshot (Mon 06:30), monthly SPC section (after the existing
archive); the existing pump timer is untouched.

### D9. Incremental detection at scale (merged from `spc-nightly-and-web-ui`, 2026-12-02)

Measured on production data: `recompute.py` rebuilds a series' whole history per
call — PELT at `jump=1` costs 8.25 s for 1,061 points (16.7 s for 2,709), and the
whole-series delete+recreate+`bulk_update` of every point row dominates (23–34 ms
per point) → the 776 k-point registry is a 5–6 h rebuild, repeated nightly and per
touched series at each 15-min ingest. Detection cost must instead be ∝ new data:

- **Append path = open-segment recompute.** `recompute_series_tail(series)`: load
  only points from the open segment's `valid_from`, run PELT on the open segment
  alone, split only it when an interior boundary appears, write only open-segment
  rows. Full re-segmentation triggers: confirmed/labelled/voided events, physicist
  recompute, corrections, verification slice. *Alternative considered:* EWMA/CUSUM-only
  incremental monitoring — rejected: misses steps inside the open segment (~1 per
  series-year in the data).
- **PELT `jump=10`** for series > 300 points (`jump=1` below): same boundaries within
  1–3 points at 20–25× less cost (0.19 s / 0.68 s on the measured series). The
  verification slice re-checks with the production setting and records drift, so the
  approximation is self-monitoring.
- **Writes**: `ingest_series` bulk-creates the new-point batch then calls the tail
  path; the full path diffs against stored state in memory and `bulk_update`s only
  changed rows (keeps the idempotency guarantee, cuts the dominant cost).

### D10. Settle-then-freeze baselines, verification slice, nightly contract

- **Baseline = Phase I over the first settling-window clean points** (daily 60,
  weekly 20, monthly 12, quarterly 6 — config in `scope.yaml`, not code constants).
  Within the window, re-estimation re-evaluates the window's points (≤ 60, cheap);
  past it the baseline is frozen and appended points cannot change any stored field
  of settled rows. This makes the baseline deterministic and order-independent, so
  append path, full path and `spc_backfill` agree **by construction** — which is what
  makes the append path exact. **Behaviour change vs the original 3.3/3.4 semantics**
  (baselines re-estimated over all segment points on every pass, creeping toward
  recent data). 60 daily points bounds the σ̂ (std) relative error ≈ ±9 % (vs ±24 %
  at n=10).
- **Rolling verification slice**: `SpcSeries.last_full_check` (nullable timestamp,
  additive migration). Nightly: fully re-segment oldest-`last_full_check`-first up to
  `SPC_VERIFY_FRACTION` (default 1/14 of the registry) or `SPC_NIGHTLY_BUDGET_MINUTES`
  (default 45). A full result disagreeing with stored state (moved/vanished boundary)
  is logged as segment drift, stored, and creates a candidate `SpcEvent` (type
  unknown, source inferred, note "verification drift").
- **Nightly contract** (the service lives here; task 5.5 `spc_nightly` registers the
  schedule and extends it with forecasting refresh): incremental pass over series with
  new points (recency order) → verification slice → stop cleanly at the budget and
  resume next night without duplicate work; everything detached. Steady state:
  appends ≈ seconds/day; slice ≈ 55 k points/night ≈ minutes at `jump=10` with
  diff-limited writes vs 5–6 h today.

### D11. SPC web surfaces

- **Overview `/spc/`**: series grouped by unit (per-unit default view, filters
  `?unit=&tier=&status=`), one row per series: open-segment centre / σ / clean-n,
  baseline mode, latest signal outcome, noise-changed, filtered count, last event
  date, chart link; "insufficient" below tier floors, "not forecast yet" in the
  forecast column until §5 lands (`SpcForecast` rows render automatically when they
  exist). Permission: `qa.can_view_charts`.
- **Series chart `/spc/series/<id>/`**: PNG via the existing `trend_engine` renderer
  with opt-in event annotation (segments, limits, EWMA/CUSUM flags, event markers);
  forecast band/crossing table slots render when forecast rows exist. Implements task
  6.1 early — legacy archived reports stay byte-identical (annotation opt-in).
- **Navigation**: "SPC" entry in the "Trends and Analysis" dropdown +
  homepage quick-link, gated `qa.can_view_charts`; `{% url %}` names resolve under
  the `/qatrack/` prefix automatically. SPC views get
  `@xframe_options_sameorigin` (keeps a future Homepage iframe tab possible without
  weakening the site-wide DENY).
- **Homepage launcher**: one "SPC Review" card in `~/docker-homepage/config/services.yaml`
  (`href: /qatrack/spc/`); config-only, Caddy already routes `/qatrack/*`.

## Risks / Trade-offs

- [Alert fatigue from over-sensitive change-point detection on noisy series] → PELT
  penalty calibrated on the shadow-period data; per-series penalty override; the
  false-alarm acceptance test is defined on *candidates and red/amber states*, not
  raw rule signals (in-control rule signals alone run of order ten per machine-month
  across ~50 daily series, so measuring on them would be unachievable by design).
- [Inferred "calibration" candidates that are actually faults] → labelling is
  explicit; "unknown" persists and escalates if unexplained > 2 weeks; the three-way
  consistency (MPC step vs re-baseline flag vs monthly IC) is shown in the dialog.
- [Baseline-relative MPC output drift conflates machine drift with EPID panel drift]
  → Daily Constancy and monthly IC series charted alongside; the crossing table is
  framed as "MPC-relative"; IC anchor overlaid on the same chart.
- [Mixed-scale monthly IC "Output" values corrupt baselines] → per-unit/era scale
  detection at ingest; unresolvable scales filtered and surfaced for a data fix.
- [New leaf list leaks into existing reports] → non-canonical frequency +
  `auto_schedule=False` + regression tests over all five selection rules (daily
  bundle prefix, archive frequency+has-data, compliance due-date, trend daily tier,
  trend periodic tier).
- [Silent misconfiguration of series scope] → `spc_backfill --dry-run` summary
  (series count, point counts, filtered counts) reviewed before enabling; scope is
  declarative and auditable in admin.
- [External runner drift (leaf import outside repo)] → runner subclass kept minimal,
  backed up, exercised by a smoke check; QCPump upgrade procedure documents
  re-applying the override.
- [statsmodels/ruptures added to prod venv] → pinned and numpy-1.x compatible;
  deployed via the existing `uv sync` path; pure-Python wheels.

## Migration Plan

0. Take the established DB backup (`backup.sh`) **before the first migrate** — dev
   and prod share the database.
1. Merge app + models + management commands behind `SPC_ALERTS_ENABLED=False`
   (shadow); `python manage.py migrate` (additive tables only).
2. `spc_sync_series`; `spc_backfill --dry-run` review → real backfill;
   `spc_scan_mpc_checkxml` for all shares (read-only). **Executed 2026-12-02,
   actual sequence (approved switch-over):** kill the old-semantics backfill →
   apply migrations → scope imported re-baseline events via
   `event_scoping.scope_existing_events` (BEFORE the recompute, so non-MPC
   series keep unsplit history) → `spc_backfill --apply --no-recompute` (finish
   ingestion) → `spc_recompute_all` (full pass under current semantics; 69 min
   for 8,122 series; performance record in task 7.7).
3. Create `MPC Leaf Checks: Collimation Devices` (`setup_mpc_leaves`); deploy the
   runner subclass; verify one machine cycle (leaf TLIs only for collimation
   sessions; aggregate lists unchanged; no valueless TLIs). Leaves accrue from
   deployment.
4. Shadow period 4–6 weeks: review page live, no emails; tune penalties/thresholds;
   run `spc_validate` (positive controls, known episodes, candidate false-alarm
   rate, backtest table).
5. Enable alerts for the reviewer groups; register schedules
   (`setup_spc_schedules`).
6. Rollback: disable schedules + flag; SPC tables are additive and unused by
   clinical workflows, so removal is a safe `migrate` reverse.

## Open Questions

- ~~Whether to backfill individual leaves from historical `Results.csv` files~~ —
  **RESOLVED 2026-12-02**: leaf backfill completed (389 TLIs, 0 valueless); the
  leaf-only pump subclass (`LeafOnlyMPCPump`) feeds ongoing sessions.
- Public-holiday calendar source for working-day horizons (AU NSW) — pluggable;
  default weekdays-only until a calendar feed is chosen. Matters for 5.3's
  working-day crossing horizons.
- ~~Gating signal-rate question (task 3.17)~~ — **RESOLVED 2026-12-03**: the 26 %
  action rate was the I-MR short-term σ misscaled on autocorrelated data; σ basis
  revised to settle-window std + 3σ limits (26 % → 7.8 %, daily 6.2 %). Residual
  action is CUSUM firing on genuine sustained wander — tuned during shadow (7.3).
