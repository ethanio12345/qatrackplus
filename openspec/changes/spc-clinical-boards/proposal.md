# spc-clinical-boards

## Why

Red on a QA board must mean the myQA action limit, but four gaps break that today:
(1) QATrack+ cannot fail one-sided myQA conditions (`BoundingType = 1` — gamma/DTA
pass rates, EDW relative dosimetry, chamber reading std-dev): their thresholds are
flattened into symmetric bands, so myQA-recorded warnings and failures import as "ok"
(14 of 119 gamma readings below 95% in 400 days, minimum 83.9%, all "ok", sessions
auto-approved). (2) Daily Constancy — the highest-frequency clinical test — has no
warning tier at the source (`WarnOn == FailOn` in myQA for all 9 conditions), so an
MPPG 8.b "warning range" cannot be displayed for it. (3) MPC series (3,241 of 5,133
tracked series with data; 63%) share pages with clinical data although their limits are
Varian machine thresholds, not clinical action limits; and the current overview labels
series by their last *historical* signal (85% of warn/action labels are older than
7 days), reporting history as if it were now. (4) The SPC ingest silently drops
backdated sessions: 5,192 readings from the last 90 days — including roughly half of
all daily-constancy readings — were imported into QATrack after their series' watermark
had passed them and can never be picked up by the current ingest, so the clinical
lane's states, durations and levels would be computed on incomplete data.

## What Changes

One change, four phases (code-only deploys, no migration expected):

- **Phase 0 — ingest catch-up.** The ingest additionally picks up any reading of a
  tracked series that has no analysis point, even when it sits below the series
  watermark, and a series that receives older points is re-segmented over the merged
  history. A one-off backfill recovers the 5,192 readings currently missing (449
  series, measured 2026-12-08), and a read-only coverage report (`spc_coverage`) makes
  any remaining unanalysed readings visible per scope area on the weekly assessment.
- **Phase 1 — limits integrity.** The myQA importer reads `BoundingType`/`LimitTendency`
  and honours one-sided limits (`lt=1` lower bound, `lt=2` upper bound) both in
  per-instance verdicts and in the QATrack tolerance band (open side = `None`).
  `myqa_validate` compares one-sided thresholds instead of skipping them. A new
  `fix_myqa_onesided` command re-evaluates affected historical instances from their
  source execution (via the stored `*_taskid`), dry-run by default. A tolerance
  catalogue page (`/spc/tolerances/`) lists every test x unit band with integrity
  flags (zero-width, missing, one-sided, peer mismatch, absolute/percent type mismatch)
  and an MPPG 8.b reference column driven by a YAML file.
- **Phase 2 — clinical board.** `/spc/` becomes the clinical lane under the MPPG 8.b
  vocabulary: red = beyond the myQA action limit (latest instance `pass_fail = action`);
  amber = outside tolerance (monthly: myQA WarnOn; daily: the statistical normal range,
  explicitly labelled statistical); "in warning range for N sessions"; trend shown as a
  glyph, never a colour. Series state reflects the latest instance; past flags are
  demoted to counts. A representative-output panel answers "what is the beam running at
  today" per energy x instrument (level = the engine's stored per-point EWMA with its
  SEM; typical single-day spread from the series' own trailing residuals; daily-array
  vs MPC agreement row). The weekly review becomes a physics assessment page (no
  sign-off). Forecast red/amber states display as "trend alert" so the word red means
  only the myQA action limit. Ad-hoc lookup over any unit/series/period/retired list
  with CSV export.
- **Phase 3 — MPC board.** `/spc/mpc/` presents the MPC areas (`mpc`, `mpc_leaf`) with
  the full engine capability; MLC leaf series render as a bank x leaf heatmap with
  drill-down (never a flat 2,880-row list); Varian MPC thresholds appear as reference
  lines labelled "machine threshold".
- **Bookkeeping.** After `spc-engine` archives, fold the superseded `/spc/` overview
  wording into this change's `spc-web-ui` delta.

## Capabilities

### New Capabilities

- `spc-ingest-catchup`: watermark-proof ingestion of backdated readings, out-of-order
  re-segmentation, and the data-coverage report.
- `spc-clinical-board`: clinical lane surfaces — status vocabulary, latest-instance
  state, warning-range duration, representative-output panel, tolerance catalogue,
  weekly physics assessment, lookup/export, navigation.
- `spc-mpc-board`: MPC lane surfaces — beam-check board with machine-threshold
  reference lines, MLC leaf bank view with drill-down, trend-alert display.

### Modified Capabilities

- `myqa-dosimetry-tolerances`: one-sided myQA limits (`BoundingType = 1`) now produce
  correct per-instance verdicts and one-sided QATrack tolerance bands instead of
  un-failable symmetric bands.
- `myqa-validation-diff`: the validator compares one-sided thresholds (including the
  low side) instead of silently skipping them.

## Impact

- `qatrack/myqa_import.py` (`extract_numeric`, `_compute_pass_fail`,
  `_get_or_create_tolerance`, `import_session`), `qatrack/qa/management/commands/myqa_validate.py`,
  new management commands `fix_myqa_onesided` and `spc_coverage`.
- `qatrack/spc/`: `scope.yaml`/`scope.py` (lane configuration, amber rule record),
  `services/ingest.py` and `services/nightly.py` (backdated catch-up),
  `views.py`, `charting.py`, `urls.py`, `notifications.py` (display wording), new
  services (clinical status, representative output), templates.
- No database migrations expected; myQA access stays read-only; alerts remain off
  (spc-engine shadow mode until its 7.3 sign-off).
- No new dependencies.

## Scope

Phases ship in order; Phases 0 and 1 have no dependency on the later phases and can
deploy alone. The lane split is presentation over stored engine state — the series
registry, schedules and detection algorithms are unchanged; Phase 0's ingest catch-up
is the single ingestion change.

## Non-goals

- Detection-engine changes, baseline re-alignment, PELT/CUSUM threshold tuning
  (owned by spc-engine 7.3). The single exception is Phase 0's ingest catch-up, which
  changes ingestion coverage only — detection algorithms are untouched.
- myQA configuration changes (setting WarnOn for Daily Constancy stays a physicist
  decision in myQA, outside this change).
- Sign-off/approval workflow; print/PDF output; a JavaScript charting library.
- Changing Varian MPC thresholds; enabling alerts.

## Risks

- **Statistical amber rate was measured on the ingested half of daily data.** The
  chosen rule (two consecutive sessions carrying a beyond-limits or CUSUM signal;
  1.5% mean, 6.7% worst day over 180 days) is re-measured after the Phase 0 backfill
  and after spc-engine 7.3 CUSUM tuning, against the budget (mean at most 5% per
  data-day, no single day above 10%).
- **Phase 0 changes stored series state** (new points; re-segmentation of the 449
  affected series). Mitigated by idempotent ingestion, the existing diff-limited
  persistence, and the full test suite plus a nightly verification slice before deploy.
- **The one-sided backfill moves genuinely failed sessions into the review queue.**
  Mitigated by the dry-run list being reviewed before `--apply`.
- **Representative-output estimator evidence is from 4 units x 4 energies over 365
  days.** Each series computes its own spread from its own trailing residuals, so the
  panel adapts per series; a single day's reading carries an irreducible ~±0.25%
  (daily array) / ~±0.17% (MPC) spread that the panel displays rather than hides.
- **`spc-web-ui` exists only as an unarchived spc-engine delta**, so the superseding
  delta cannot be written until that change archives (bookkeeping task).

## Test Strategy

Per-task pytest unit tests (SQLite settings swap per AGENTS.md); Django test-client
tests for every page and permission gate; one Playwright pass on the throwaway stack
for the surfaces; read-only production verification (backfill dry-runs, amber-rate
measurement, coverage report); `openspec validate --change spc-clinical-boards`.
