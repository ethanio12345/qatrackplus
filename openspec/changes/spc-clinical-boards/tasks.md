# spc-clinical-boards — Tasks

## 0. Phase 0 — ingest catch-up (data-completeness prerequisite)

- [x] 0.1 `qatrack/spc/services/ingest.py` — backdated catch-up: ingestion also selects instances of the series that have no analysis point (anti-join on the point FK), lookback bounded by the newest held point, regardless of watermark; idempotent (one point per instance). Verify: unit tests — a backdated session gains points, a second run adds none.
- [x] 0.2 `qatrack/spc/services/nightly.py` + `services/recompute.py` — a series that received older points is re-segmented over the merged history: flagged for full recompute, honoured by the nightly pass before the verification slice, and executed immediately by the one-off backfill. Verify: test — inserting older points rebuilds segments/signals across the inserted region and the append path stays consistent.
- [x] 0.3 New `qatrack/spc/management/commands/spc_coverage.py` — read-only per-area report of tracked readings without an analysis point (direct per-series count; ~30 s for the registry), feeding the assessment summary. Verify: command test on seeded data; prod runtime and output recorded under `pdf/`.
- [x] 0.4 Production backfill: run the catch-up across the registry, recompute the affected series (449 series / 5,192 readings measured 2026-12-08), then `spc_coverage` reports zero. Verify: before/after counts and the recomputed-series list recorded under `pdf/`; next nightly verification slice green.

## 1. Phase 1 — one-sided myQA limits (ships independently)

- [x] 1.1 `qatrack/myqa_import.py` — `extract_numeric`: add `tcne.BoundingType` and `tcne.LimitTendency` to the SELECT and expose `bounding_type`/`limit_tendency` in the per-condition result dict. Verify: extend the extract tests with a mocked row asserting the new keys.
- [x] 1.2 `qatrack/myqa_import.py` — `_compute_pass_fail(..., bounding_type=2, limit_tendency=0)`: one-sided verdict branches (lower/upper, warn==fail → action, `Expected` not required for BoundingType 1, relative-one-sided → `no_tol` + logged warning). Verify: verdict-matrix tests in new `qatrack/qa/tests/test_myqa_one_sided.py` covering lower-bound fail/warn, upper-bound warn, equal warn/fail, missing Expected, relative guard, and existing symmetric cases unchanged.
- [x] 1.3 `qatrack/myqa_import.py` — `_get_or_create_tolerance(..., bounding_type=2, limit_tendency=0, expected=None)`: one-sided bands (lower: `tol_low`/`act_low` offset from reference = Expected or WarnOn, upper fields NULL; upper mirrored), exact-match lookup extended to NULL sides, savepoint/name-collision fallback reused. Verify: band-shape tests in `test_myqa_one_sided.py`; `test_tolerance_collision.py` still green.
- [x] 1.4 `qatrack/myqa_import.py` — `import_session` wiring: pass the new fields through to `_compute_pass_fail`/`_get_or_create_tolerance`, relax the UTI tolerance/reference refresh condition for Expected-less one-sided links. Verify: session-import test (mocked myQA rows) asserting instance verdict, tolerance snapshot, reference, and that an action instance keeps its TLI unreviewed.
- [x] 1.5 `qatrack/qa/management/commands/myqa_validate.py` — compare one-sided thresholds on the bounded side (WarnOn↔`tol_low`/`tol_high`, FailOn↔`act_low`/`act_high`); missing bounded side → tolerance diff. Verify: validate tests for one-sided mismatch, one-sided match, and unchanged symmetric comparison.
- [x] 1.6 New `qatrack/qa/management/commands/fix_myqa_onesided.py` — discover affected (TaskName, condition) pairs from myQA (BoundingType 1, sentinel thresholds 0/1e5/1e9 excluded), re-evaluate each session's instances from that session's own execution via the stored `*_taskid`, update verdict/tolerance/reference, call the TLI auto-review, dry-run default with a full change list, `--apply`, idempotent, log to `pdf/`. Verify: command tests with a mocked myQA fetch — dry-run writes nothing, apply corrects verdicts and review state, second apply reports zero changes.
- [x] 1.7 Production backfill: run `fix_myqa_onesided` dry-run on prod, review the affected-session list with the user, then `--apply`; run `myqa_validate` afterwards. Verify: dry-run list and apply summary saved under `pdf/`, counts match, resulting review-queue delta enumerated.
- [x] 1.8 New `qatrack/spc/services/catalog.py` — tolerance catalogue rows and integrity flags (zero-width, missing, one-sided, peer mismatch within a dashboard class, absolute/percent type mismatch). Verify: unit tests over synthetic UTI/tolerance sets covering each flag.
- [x] 1.9 New `qatrack/spc/mppg8b_reference.yaml` + loader — guideline reference tolerance/action values per mapped test family with citation. Verify: loader tests for family match, non-match, and override precedence.
- [x] 1.10 `qatrack/spc/views.py` + `templates/spc/tolerances.html` + `urls.py` — catalogue page at `/spc/tolerances/` with chart-view permission and `@xframe_options_sameorigin`. Verify: test-client tests — render with flags and reference columns, permission denied otherwise, xframe header present.
- [x] 1.11 Phase 1 deploy + verification: full SQLite-swapped pytest green, `openspec validate --change spc-clinical-boards`, `deploy_to_prod.sh --code` + wsgi touch, next 03:37 UTC import clean. Verify: CI command green; import log clean on prod.

## 2. Phase 2 — clinical board and assessment

- [x] 2.1 `qatrack/spc/scope.yaml` + `scope.py` — `dashboard.lanes` mapping (mpc/mpc_leaf → mpc lane; the six clinical areas → clinical) with loader. Verify: loader tests — mpc areas map to the mpc lane, clinical areas to clinical, unknown areas resolve safely.
- [x] 2.2 `qatrack/spc/views.py` — lane-scoped querysets for the dashboard and class tables at `/spc/`. Verify: test-client tests — MPC series absent from clinical tables/matrices, clinical series present, class tabs unchanged.
- [x] 2.3 New `qatrack/spc/services/clinical.py` — clinical status derivation: verdict-based monthly states, statistical daily states (two-consecutive-session rule), zero-width/not-applicable guard, warning-range duration in consecutive sessions, cadence-aware staleness (7 d daily / 45 d monthly), trailing-90-day flag count, as-of date. Verify: unit tests per rule including an old-flag-demoted case and a stale-instrument case.
- [x] 2.4 New `qatrack/spc/management/commands/spc_amber_rate.py` — read-only measurement of candidate daily amber rules against the budget; re-confirm the recorded rule (`limits_cusum_x2`: two consecutive sessions) after the Phase 0 backfill and record rule, rate and date in `scope.yaml` (`dashboard.amber_rule`). Verify: command test on synthetic data printing per-rule rates; post-backfill prod re-run saved under `pdf/` showing the rule within budget (mean ≤ 5% per data-day, no day > 10%).
- [x] 2.5 `templates/spc/dashboard.html` + class-table templates — vocabulary columns: clinical state, source label (myQA / statistical), warning-range duration, trend glyph, as-of date, flag count. Verify: test-client rendering tests including a statistical-amber label and a not-applicable row.
- [x] 2.6 New `qatrack/spc/services/representative.py` — representative level (stored per-point EWMA), expected-today (previous EWMA), innovation, trailing spread (last 60 clean points), level uncertainty (√(λ/(2−λ)) × spread), unit common mode, array-vs-MPC same-day agreement. Verify: unit tests with synthetic series — known EWMA values, an unusual day, an instrument-disagreement case, stale instrument.
- [x] 2.7 Unit representative-output panel — view data assembly + template section on the unit view. Verify: test-client tests — per-energy × instrument rows, typical/unusual verdicts, stale instrument shows as-of.
- [x] 2.8 `qatrack/spc/charting.py` + `views.py` — optional overlay support (second series, labelled threshold lines) and correlated-series overlay wiring on the series chart. Verify: render tests; the byte-identical legacy `trend_engine` regression test stays green.
- [x] 2.9 `qatrack/spc/views.py` + `templates/spc/review.html` — weekly assessment rework: clinical red/amber list with source, warning-range durations and trend glyphs; reviewer gating, class tabs, candidate and noise sections kept; data-coverage summary shown; no sign-off control. Verify: test-client tests — reviewer 200 with durations and the coverage row rendered, non-reviewer 403, no approval control in the DOM.
- [x] 2.10 `qatrack/spc/notifications.py` + `qatrack/reports/qc/spc_section.py` + templates — forecast states display as "trend alert (high/medium)" on surfaces and in the digest; stored state values unchanged. Verify: digest test asserts the new wording; monthly-section test updated; no `red/amber` wording remains on clinical surfaces.
- [x] 2.11 `qatrack/spc/views.py` + `urls.py` + template — lookup page (unit/name/area/tier/period filters, retired lists included) with CSV export. Verify: test-client tests — retired-list series findable, CSV content matches the date range, permission gated.
- [x] 2.12 `qatrack/templates/site_base.html` — navigation entries for the clinical board and MPC board, chart-view gated, prefix-safe. Verify: tests per the 6.1b pattern — entries present for permitted users, absent otherwise, prefixed URLs resolve.
- [x] 2.13 Phase 2 deploy + verification: full pytest green, code-only deploy + wsgi touch, pages render 200 through Caddy, Mon 06:30 snapshot renders the assessment page, alerts still off. Verify: prod checks recorded; snapshot file regenerated.

## 3. Phase 3 — MPC board

- [x] 3.1 `qatrack/spc/views.py` + `templates/spc/mpc.html` + `urls.py` — MPC beam-check board at `/spc/mpc/` grouped by machine and energy with machine-threshold reference lines labelled as such. Verify: test-client tests — only MPC-area series listed, threshold label present, clinical vocabulary absent.
- [x] 3.2 Leaf bank view — aggregation service + `templates/spc/leaf_bank.html` heat map (bank × leaf per machine/energy, axes from the series transform grouping and source series) with drill-down to the leaf series chart. Verify: aggregation unit tests (a standout leaf is rankable), test-client heat map + drill-down tests, and a performance test (bank view renders in ≤ 1 s with 360 seeded leaf series; measured 39 ms for the on-the-fly latest-point query).
- [x] 3.3 Playwright browser pass on the throwaway stack (AGENTS.md pattern): clinical dashboard, catalogue, representative-output panel, assessment, MPC board, leaf bank. Verify: screenshots + assertions saved under `pdf/`; scratch settings removed afterwards.
- [x] 3.4 Phase 3 deploy + verification: full pytest green, code-only deploy, MPC board renders 200 through Caddy. Verify: prod check recorded.

## 4. Bookkeeping

- [x] 4.1 After `spc-engine` archives: add `specs/spc-web-ui/spec.md` to this change as a MODIFIED delta superseding the overview requirement's lane/vocabulary wording, and re-validate. Verify: `openspec validate --change spc-clinical-boards` green with the delta present.
- [x] 4.2 `AGENTS.md` — document the new commands (`fix_myqa_onesided`, `spc_amber_rate`), the amber rule record, the catalogue, and the lane split. Verify: `tests/test_docs.py` green (every documented command resolves).
- [x] 4.3 Final validation: walk every spec scenario against the implementation; full SQLite-swapped pytest; `openspec validate --all`. Verify: checklist of scenarios → test/status recorded in this file's completion notes.

## Completion notes

### 4.3 scenario → test checklist (final validation, 2026-12-09)

**spc-clinical-board** (26 scenarios — `specs/spc-clinical-board/spec.md`)

| Scenario group | Tests | Status |
|---|---|---|
| Lane separation (MPC absent from clinical, clinical absent from MPC, reversible without data changes) | `spc/tests/test_lanes.py` (loader + queryset separation), `test_dashboard.py` | PASS |
| Monthly breach red from myQA verdict; daily statistical amber labelled; trend never clinical colour; degenerate band not-applicable; old flag demoted; as-of visible; durations counted (amber + cadence) | `spc/tests/test_clinical.py` (rule unit tests), `test_dashboard.py` + `test_clinical_views.py` (render), `test_schedules.py` (e2e) | PASS |
| Representative panel (typical day, unusual day, common-mode disagreement, stale instrument) | `spc/tests/test_representative.py`, `test_unit_board.py` | PASS |
| Amber budget (over-budget candidate rejected; chosen rule recorded with evidence) | `spc/tests/test_amber_rate.py`; recorded rule `limits_cusum_x2` in `scope.yaml` `dashboard.amber_rule`; post-backfill measurement `pdf/spc_amber_rate_post_backfill.log` | PASS |
| Catalogue (one-sided band visible, peer mismatch flagged, guideline reference shown) | `spc/tests/test_catalog.py` | PASS |
| Weekly assessment (reviewer assesses without sign-off, coverage gap visible, non-reviewer denied) | `spc/tests/test_review.py`, `test_schedules.py` | PASS |
| Lookup (retired list findable, CSV export carries readings) | `spc/tests/test_lookup.py` | PASS |
| Both lanes reachable and gated | `spc/tests/test_overview.py` (`TestNavigation`), `test_lanes.py` | PASS |

**spc-mpc-board** (6 scenarios — `specs/spc-mpc-board/spec.md`)

| Scenario | Tests | Status |
|---|---|---|
| Machine threshold labelled, not clinical | `test_overview.py` (word-boundary vocabulary guard + `machine_thresholds=1`), prod check `pdf/spc_phase3_deploy_checks.log` | PASS |
| Full engine capability reachable | `test_overview.py` (machine × energy board, engine states) | PASS |
| A problem leaf is findable | `test_leaf_bank.py` (`test_standout_leaf_ranked_first`, rank titles) | PASS |
| Leaf series never render as a flat list | `test_overview.py` (exclusions) + `test_leaf_bank.py` (bank view owns them) | PASS |
| Forecast state displays as trend alert | `test_notifications.py`, `test_forecast_states.py` | PASS |
| Digest wording matches the surfaces | `test_notifications.py` | PASS |

**spc-ingest-catchup** (5 scenarios) → `spc/tests/test_catchup.py`, `test_ingest.py`, `test_coverage` paths in `test_catchup.py` — PASS.

**myqa-dosimetry-tolerances** (11 scenarios) → `qa/tests/test_myqa_one_sided.py` (band shapes, warning mapping, dry-run/apply/no-op) — PASS (prod backfill 552 verdicts, `myqa_validate` 0 diffs).

**myqa-validation-diff** (3 scenarios) → `qa/tests/test_validate.py` — PASS.

**Final gates**
- Full SQLite-swapped pytest: 1740 passed, 4 skipped (`-m "not selenium"`) — final run includes the MPC board, leaf bank (incl. the ≤ 1 s / 360-leaf perf guard), all cache tests, docs tests.
- `openspec validate --all`: `change/spc-clinical-boards` ✓ (all five delta specs clean). Two unrelated main specs (`descriptive-test-names`, `myqa-sync`) carry pre-existing validation warnings from earlier changes — not touched by this change.
- Playwright browser pass on the throwaway stack: 27/27 checks (`pdf/spc_browser_*.png`).
- Phase 3 deployed to prod at `ed8b3737`; prod page checks + cache timings + vocabulary guards in `pdf/spc_phase3_deploy_checks.log`.
