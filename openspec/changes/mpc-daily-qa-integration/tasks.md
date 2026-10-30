# Tasks

## 1. Daily bundle MPC section

- [x] 1.1 Add `resolve_mpc_utcs(unit)` to `qatrack/reports/qc/daily_bundle.py` (active UTCs named `MPC: *` on the unit).
- [x] 1.2 Pass `[constancy, *mpc]` UTCs to a single `TestListInstanceDetailsReport` render in `render_daily_bundle_pdf`; document the chronological-interleave choice (vs merged PDFs) in the module docstring.
- [x] 1.3 Record included MPC suites in `generate_daily_bundles` summary (`rendered[].mpc`).
- [x] 1.4 Update `resolve_rt_daily_utc`/`resolve_daily_pair` docstrings (RT stays excluded; helpers historical).

## 2. Tests

- [x] 2.1 Resolver tests: only `MPC: *` active UTCs; per-unit scoping; empty when absent.
- [x] 2.2 Render tests: `report_opts["unit_test_collection"]` == `[constancy, mpc...]`; RT pk excluded; constancy-only unit renders.
- [x] 2.3 Summary test: `rendered[].mpc` lists suite names.

## 3. Verification

- [x] 3.1 ruff + black + `manage.py check` clean.
- [x] 3.2 `pytest qatrack/reports/tests/test_daily_bundle.py` green (14 passed, sqlite swap procedure).
- [x] 3.3 After the historical backfill completes: regenerate one daily bundle for a month with MPC data and eyeball the PDF (constancy + MPC sections, chart links). Verified 2026-10-30 with live LA524 data (4 MPC UTCs + Daily Constancy, 164 MPC rows in the PDF).

## 4. Ops follow-ups (post-backfill)

- [ ] 4.1 Decide whether to deactivate the decommissioned units' (LA414/LA512) MPC UTCs after the one-shot backfill so they don't show perpetually overdue in due/overdue reporting.
- [ ] 4.2 Update `AGENTS.md` (top-level + reports) with the MPC pump/runbook section (Phase 4 of the MPC plan).
- [ ] 4.3 Confirm with physics: Coast (CST) MPC discontinued since 2026-10-16 — deactivate CST MPC UTCs/pump or keep polling?
