# spc-clinical-boards — Design

## Context

The proposal records the motivation (one-sided myQA limits are un-failable; Daily
Constancy has no warning tier at the source; MPC shares pages with clinical data; the
board reports historical flags as the current state). Facts this design builds on,
established by read-only audit of production and myQA:

- myQA limit semantics (verified against myQA's own flagged rows): `BoundingType = 2,
  LimitTendency = 0` is a two-sided tolerance about `Expected`; `BoundingType = 1,
  LimitTendency = 1` is a lower bound (pass ≥ WarnOn, warning ≥ FailOn, else fail);
  `BoundingType = 1, LimitTendency = 2` is the mirrored upper bound. All one-sided
  rows observed are `IsRelative = false`.
- `Tolerance` already supports one-sided bands (`None` = open side in
  `get_tolerance_name`, `float_pass_fail`, `clean_tols`); only the importer flattens.
- `extract_numeric` reads `Expected/WarnOn/FailOn/IsRelative` but not
  `BoundingType/LimitTendency`; `myqa_validate` compares only the high side.
- Each TestListInstance stores its myQA `TaskExecutionId` in the `{list}_taskid`
  TestInstance, so historical sessions can be re-evaluated against their own source
  execution without guessing at limit drift.
- The engine stores per-point `ewma` (λ = 0.2, half-life ≈ 3.1 working days), per-point
  CUSUM branches, signals with rule outcomes, and the `test_instance` FK; the SPC
  overview already computes lane-ready annotations in one query.
- Measured estimator evidence (4 units x 4 energies, 365 d): for the daily array a
  3-day-half-life EWMA is the best one-day-ahead predictor (RMSE 0.253 vs 0.278 for
  yesterday's value); for MPC yesterday's value wins (0.173 vs 0.198) but the panel's
  purpose is a stable level, so EWMA serves both with per-series spread displayed.
- Scope areas already split the registry (`mpc`, `mpc_leaf` vs the six clinical areas);
  `dashboard:` in `scope.yaml` already carries presentation-only config.

## Goals / Non-Goals

Goals: correct clinical red from myQA verdicts; an honest amber (warning range) with a
declared source and a measured false-alarm budget; lane separation; a representative
"today's output" readout grounded in measured estimator choice; a catalogue that makes
limit drift visible. Non-goals: any detection-engine change, myQA configuration
changes, sign-off workflow, print/PDF, a JS charting library, alert enabling.

## Decisions

### D1 — Lane configuration is declarative, URLs stay stable

`scope.yaml` gains a `dashboard.lanes` mapping (scope area name → `clinical` | `mpc`);
`scope.py` gains the loader. Views filter the existing annotated querysets by lane.
`/spc/` serves the clinical dashboard and class tables; `/spc/mpc/` the MPC board;
`/spc/tolerances/` the catalogue; the lookup page adds CSV export.
*Alternative considered:* hard-coding area names in views — rejected; the project
already treats `scope.yaml` as the declarative presentation surface and the tests
assert on it.

### D2 — Clinical status is derived from stored verdicts, never recomputed from bands

New `spc/services/clinical.py` maps the latest point/instance to a state: monthly tier —
`pass_fail = action` → red, `tolerance` → amber; single-band daily tiers — amber when
the latest point carries a stored SPC signal (labelled statistical); zero-width band or
`not_done`/skipped instance → not-applicable. Warning-range duration walks back over
consecutive instances (monthly) or days (daily); a trailing-90-day flag count replaces
colour-carrying history; the as-of date comes from the latest point.
*Alternative considered:* recomputing breach from tolerance numbers — rejected; the
audit showed zero-width bands and per-session references make that unsafe, and the
stored verdict *is* the myQA truth the user asked red to mean.

### D3 — The daily statistical amber rule is chosen by measurement against a budget

Candidate rules: (a) any stored signal on the latest point; (b) `beyond_limits` or
CUSUM breach; (c) |z| > 2. A read-only command (`spc_amber_rate`) measures each rule's
rate over the trailing window; the rule whose rate fits the budget (mean ≤ 5% of live
daily series amber per data-day, no single day above 10%) is recorded in `scope.yaml`
(`dashboard.amber_rule`). Because spc-engine 7.3 may re-tune CUSUM, the measurement is
re-runnable and the recorded choice carries its measured rate and date.

**Decision (measured 2026-12-08 over 180 days: 84 data-days, median 228 eligible
series/day):** any-signal single-session ≈26% mean — rejected; single-session
limits/CUSUM 7.5% mean / 33% worst day — rejected; |z| > 2 single-session ≈15% —
rejected; **two consecutive sessions (limits/CUSUM): 1.5% mean, 3.7% p90, 6.7% worst
day, worst unit 2.6% — selected**; three sessions 0.6% — too insensitive. Recorded as
`dashboard.amber_rule: limits_cusum_x2`. Consecutive means consecutive *sessions*
(any gap): the daily-constancy array ran 1–2 sessions per unit per week until
mid-October 2026, then roughly weekdays, with three weeks absent. Re-measured after
the Phase 0 backfill (the measurement used the ingested half of the data) and after
any 7.3 retuning.

### D4 — Representative output reuses the stored EWMA

`spc/services/representative.py`: level = the latest stored point `ewma` (already
computed by the engine; half-life ≈ 3 d matched the best measured predictor for the
array); "expected today" = the previous point's `ewma`; innovation = (reading −
expected)/spread; spread = trailing RMSE of (reading − previous `ewma`) over the last
60 clean points; level uncertainty = spread x sqrt(λ/(2−λ)) (the EWMA steady-state
factor). The unit common-mode row averages per-energy levels; the agreement row
compares array vs MPC common mode for the same day against combined spreads.
Computed per request from `SpcPoint` rows batched per unit (≈ 70 live series x 60
points — trivial); no new models, no migration. An instrument is stale when it has no
reading within its expected cadence — 7 days for daily instruments, 45 days for
monthly cadence (measured cadence: 1–5 sessions per unit per week, with three weeks
absent).
*Alternative considered:* a trailing mean — measured slightly worse than EWMA for the
array and materially worse for MPC; median — no better; ARIMA-family forecasts —
built for 30–90-day crossings, not one-step levels, and harder to explain.

### D5 — Importer fix mechanics

`extract_numeric` adds `BoundingType`/`LimitTendency` to the SELECT and result dict.
`_compute_pass_fail(..., bounding_type=2, limit_tendency=0)` gains the one-sided
branches (keyword defaults keep every existing caller and test green); one-sided
conditions no longer require `Expected`. `_get_or_create_tolerance(..., bounding_type=2,
limit_tendency=0, expected=None)` builds one-sided bands — lower bound: reference =
`Expected` or `WarnOn` when absent, `tol_low = warn − ref`, `act_low = fail − ref`,
upper fields `NULL`; upper bound mirrored — with the exact-match lookup extended to the
`NULL` sides and the existing savepoint/name-collision fallback reused. The
`import_session` UTI refresh condition relaxes to allow reference-less-of-Expected
one-sided links. `Tolerance.clean_tols` already accepts one-sided bands; no model
change. The MPC setup callers keep symmetric bands via the defaults.
Backfill `fix_myqa_onesided`: discovers affected (TaskName, condition) pairs from myQA
(`BoundingType = 1`, excluding the sentinel thresholds 0 / 1e5 / 1e9), maps them to
tests via list slug + condition slug, and for each session reads the stored
`*_taskid` → that execution's own limits (per-session accuracy rather than
task-level latest), recomputes verdict + tolerance + reference snapshot, then calls
the TLI's auto-review so review state follows the corrected verdicts. Dry-run by
default; `--apply` gated; log to `pdf/`.

### D6 — Catalogue from existing rows plus one YAML reference file

The catalogue view joins UTIs to tolerances for tracked clinical tests and computes the
integrity flags in a service (zero-width, missing, one-sided, peer mismatch within a
dashboard class, absolute/percent mismatch). Guideline references live in
`qatrack/spc/mppg8b_reference.yaml` (fnmatch on metric family / test name → reference
tolerance and action values + citation), following the centre-config YAML pattern.
*Alternative considered:* hard-coded reference table — rejected; values are
centre-editable policy, not code.

### D7 — Trend-alert wording is a display mapping, stored states unchanged

Templates and `notifications.py` map stored forecast states to "trend alert (high /
medium)" wording (including the monthly PDF section and the digest); the stored
`'red'/'amber'` values, models and forecasts are untouched. The clinical board never
uses red/amber words for anything but the myQA verdict-derived state.

### D8 — Charts remain server-rendered PNG

`charting.py` gains optional overlay support (a second series and labelled threshold
lines) using the same `Figure` + Agg pattern; the byte-identical legacy
`trend_engine` guarantee and its regression test are preserved. No JS charting
library is introduced.

### D9 — Assessment page reworks the existing review view

`weekly_review` keeps its reviewer gating, class tabs, candidate and noise sections;
the red/amber table becomes the clinical list (verdict source, warning-range duration,
trend glyph, deep links). There is no sign-off affordance today and none is added;
the Mon 06:30 snapshot job continues to render this page unchanged.

### D10 — The `spc-web-ui` supersession is deferred to the spc-engine archive

`spc-web-ui` exists only as an unarchived spc-engine delta, so this change cannot
write a valid MODIFIED delta against it yet. The final task adds
`specs/spc-web-ui/spec.md` here once spc-engine archives, superseding the overview
requirement's lane/vocabulary wording.

### D11 — The leaf bank view computes on the fly (no precompute)

Measured on production: the latest-point-per-leaf query for all 360 leaves of a unit
takes 39 ms; a trailing 30-day window (1,571 points) takes 37 ms. A bank x leaf heat
map needs only these, so there is no precomputed aggregate and no new model; the
guard is a performance test (bank view renders in ≤ 1 s with 360 seeded leaf
series). Leaf slugs do not carry bank/leaf identity — the heat map axes come from the
derived series' transform grouping (position, bank) and its source series.
*Alternative considered:* a nightly-precomputed aggregate table — unnecessary at
measured cost; revisitable only if the render budget fails.

### D12 — Ingest catch-up is a Phase 0 prerequisite (data completeness before presentation)

The watermark ingest only reads instances above `last_watermark`; sessions imported
into QATrack after the watermark passed are permanently skipped. Verified cause: the
2026-12-04 batch import created sessions dated 4–18 Nov after the watermark had
advanced past them (their TestInstance rows were created on 12-04, after the 11-18
and 11-21 sessions had already been ingested). Measured scope, last 90 days: 5,192
readings across 449 series — daily constancy 4,980 (10–18 per series, about half the
lane's readings), monthly linac 83, CT 80, ExacTrac 25, MRI 24; MPC and chambers 0.
The nightly "0 drifted" check cannot see this class of loss (it compares recompute
against stored state, not against QATrack's instances).

Mechanics: ingestion additionally selects instances of the series' (unit, test) that
have no point (anti-join on the point FK), lookback bounded by the newest held point,
regardless of the watermark; the insert stays idempotent (one point per instance); a
series that receives older points is flagged for full re-segmentation — Phase 0's
backfill recomputes the affected series immediately, and the nightly pass honours the
flag for anything that arrives later. A read-only `spc_coverage` command reports
unanalysed readings per scope area (direct per-series count, ~30 s for the registry)
and feeds the assessment page.
*Alternatives considered:* full re-ingest of the registry — unnecessary (MPC and
chambers are clean); ignoring the gap — rejected, the clinical lane would present
durations and levels computed on half the daily data. Detection algorithms are
untouched.

## Risks / Trade-offs

- [Amber rate depends on CUSUM behaviour that 7.3 may retune] → the rule is measured,
  budgeted and re-measurable; the recorded choice carries its rate and date.
- [EWMA level lags real drift by ~3 days] → the panel shows the innovation against
  "expected today", so a step is visible on day one; the level is for "what the beam
  is running at", not step detection (the engine's job).
- [Per-request panel computation could N+1] → points are fetched batched per unit;
  measured volume is trivial; if the leaf heat map proves slow in Phase 3, the
  contingency is a nightly-precomputed aggregate (small model addition) — decided then.
- [Backfill correctness depends on per-session limit retrieval] → the dry-run diff is
  reviewed before `--apply`; myQA access stays read-only; idempotency is tested.
- [Corrected verdicts move historical TLIs into the review queue] → intended
  (spec'd); the dry-run lists every affected session first.
- [One-sided `Tolerance` name collisions] → identical offset sets intentionally share
  one tolerance row; the savepoint fallback already handles truncation collisions.

## Migration Plan

Phase 1: `bash deploy_to_prod.sh --code` (no migrations) + wsgi touch; qcluster
workers import task code fresh, so the 03:37 UTC myQA import picks up the new logic
without a restart. Run `fix_myqa_onesided` (dry-run → user reviews the list →
`--apply`), then `myqa_validate`. Rollback: revert code; corrected verdicts mirror
myQA and stay correct data; review-state changes remain auditable. Phases 2–3:
code-only deploys; no schedule changes; alerts stay off (spc-engine shadow).
Every phase: SQLite-swapped pytest, `openspec validate --change spc-clinical-boards`.
