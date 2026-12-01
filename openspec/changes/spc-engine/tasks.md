# Tasks: `spc-engine`

## 1. Foundations

- [x] 1.1 Add `statsmodels>=0.14,<0.15` and `ruptures>=1.1.8,<2` to `pyproject.toml` (numpy-1.x compatible) and verify `uv sync` installs them (`uv run python -c "import statsmodels, ruptures"`).
- [x] 1.2 Create the `qatrack/spc/` app skeleton (`apps.py`, empty `models.py`, `admin.py`, `migrations/`, `tests/`, `engine/`, `services/`, `management/commands/`, `templates/spc/`, `urls.py`), register it in `INSTALLED_APPS` and root urls under `/spc/`; verify `uv run python manage.py check` passes.
- [x] 1.3 Implement models `SpcSeries` (identity unit+test+derived_kind, tier, enabled, plausibility/forecast config, last_watermark), `SpcPoint`, `SpcSegment`, `SpcEvent`, `SpcSignal`, `SpcForecast`, `FleetStat` per design D2 with indexes on (series, work_completed) and (unit, date); verify model unit tests (constraints, derived-kind identity) pass on SQLite (`cp deploy/sqlite/local_settings.py qatrack/local_settings.py`, restore afterwards per AGENTS.md gotcha 9).
- [x] 1.4 Generate migrations, register models in admin, take the DB backup, then apply `uv run python manage.py migrate spc` (additive tables; dev repo shares the production DB); verify `manage.py showmigrations spc` and `manage.py check` are clean.

## 2. Series scope and ingestion

- [x] 2.1 Implement the declarative scope config (`qatrack/spc/scope.yaml`: tracked tests/metrics per tier, energy grouping, plausibility ranges, derived transforms, forecast-eligible and fleet-eligible flags) plus loader and idempotent `spc_sync_series`; verify a unit test builds the expected series set for a seeded unit (MPC, Daily Constancy incl. DXR kV, CT, MRI, chamber) and excludes HDR.
- [x] 2.2 Implement watermark-polling ingestion (15-min `spc_ingest` task: TestInstances newer than each series' `last_watermark`, numeric and `skipped=False`, appended in work-completed order) with plausibility filters (filtered values retained and marked); verify a unit test marks a seeded MPC 6X output of 83 % as filtered and a normal value as clean.
- [x] 2.3 Implement derived-series computation (`bank_residual`, `deviation`) keyed by `derived_kind` so list migrations keep history; verify a unit test simulating the chamber Q → Quarterly list rename appends to the same series, and a leaf session yields raw + bank-residual values.
- [ ] 2.4 Add `setup_mpc_leaves`: discover the 480 leaf row names from recent Collimation Devices `Results.csv` files (slug ports mirroring `setup_mpc_tests`), create the shared `MPC Leaf Checks: Collimation Devices` list with per-row Threshold tolerances and UTCs with frequency "Other" and `auto_schedule=False`; verify `--dry-run` lists 480 tests, run is idempotent, and a seeded UTC is absent from `select_archive_utcs`.
- [ ] 2.5 Add the runner-side `LeafOnlyMPCPump` subclass in `~/qcpump-runner/run_mpc_pump.py` (back up the file first): override `include_test` (leaf rows only), `id_for_record` (`.../leaves` suffix) and restrict records to Collimation Devices sessions (QCPump has no empty-payload guard); add one `MPC_LEAF_<M>` config per machine and select the subclass by name prefix; verify a single-machine cycle (`--pumps MPC_LEAF_LA5`) creates leaf TLIs only for collimation sessions with zero valueless TLIs, aggregate lists unchanged, and a second cycle is a no-op.
- [ ] 2.6 Add no-leak regression tests asserting the leaf UTC is absent from `resolve_mpc_utcs`, `select_archive_utcs`, `due_overdue_rows`, `daily_constancy_utcs` and `periodic_utcs`; verify the suite passes and each asserted resolver is exercised.

## 3. Detection engine

- [ ] 3.1 Implement cleaning (`engine/cleaning.py`): per-series physical-range filter before segmentation and within-segment Hampel (window 21, 3·MAD) after; verify unit tests on synthetic series with injected outliers and a step produce the expected excluded indices and keep the step.
- [ ] 3.2 Implement segmentation (`engine/segments.py`): event-known boundaries as hard constraints, PELT ("rbf") within them with tier-aware min_size (daily 10 / weekly 6 / monthly 5 / quarterly 4); verify a synthetic step series yields a boundary within ±1 point of the true step.
- [ ] 3.3 Implement Phase I baselines (`engine/baselines.py`): median centre, MR̄/1.128 sigma on Nelson-clean consecutive points, tier floors (daily 10 / weekly 6 / monthly 5 / quarterly 4); verify constants against published I-MR reference values in a unit test.
- [ ] 3.4 Implement the provisional baseline (inherited σ_MR + last clean pre-boundary centre, marked provisional; centre re-estimated after daily 5 / weekly 3 / monthly 3 / quarterly 2 clean points); verify unit tests: monitoring continues on the first post-boundary point and the provisional marker clears at the floor.
- [ ] 3.5 Implement Phase II monitoring (`engine/monitor.py`): 3σ breach (limits ±2.66·MR̄), EWMA λ=0.2/L=2.86, two-sided CUSUM k=0.5/h=5, Nelson 1–4, persisted per point; verify unit tests: beyond-limits point is action, sustained small shift trips EWMA/CUSUM, in-control series stays ok.
- [ ] 3.6 Implement noise-change detection (>50 % σ_MR change across consecutive segments) raising the distinct noise-changed signal; verify a unit test on synthetic variance-increase data.
- [ ] 3.7 Implement idempotent recomputation semantics; verify backfill equals incremental results on a seeded series (equal segments, baselines, statuses, no orphan signals).
- [ ] 3.8 Wire ingestion → incremental detection and add `spc_backfill` with `--dry-run` summary (series/point/filtered counts); verify a dry-run on the production DB reports ≈848k in-scope points and the known hazard values are counted as filtered, then a real backfill populates `SpcPoint`/`SpcSegment`/`SpcSignal`.

## 4. Events

- [ ] 4.1 Implement the `Check.xml`/`UpgradeBackup` share scanner (`spc_scan_mpc_checkxml`): per-share incremental state file, ThreadPool-32 full scan, read-only, `mpc_rebaseline` on BaselineUUID/datetime transitions or `IsBaseline=true`, `software_upgrade` from archive names; verify fixture-based unit tests (sample Check.xml set) create the expected events and a second scan is a no-op.
- [ ] 4.2 Verify the scanner against the real shares (ops check): LA5 2026-02-06 and 2026-10-30 6X re-baselines and the LA3 2023-11-20 upgrade are found, and no share file is modified; record the counts found.
- [ ] 4.3 Implement candidate-event creation from unexplained change points with the ±2-day coincidence scan (monthly dosimetry TLIs, Down Day TLIs, TLI comments) and likelihood ranking; verify a seeded scenario where a step one day after a monthly session lists that session first.
- [ ] 4.4 Implement the event service operations (`services/events.py`): confirm (close ticked segments, reset signal state, store adjustment, create/link `service_log.ServiceEvent` with seeded ServiceType/UnitServiceArea rows, resolve alarms, recompute forecasts), label (planned_service/component_replaced/epid_calibration/data_error/unknown), reject, manual/retroactive entry, and undo (void event + void linked service event, merge segments, recompute); verify unit tests cover each label's effects, data_error excluding without a boundary, and undo restoring prior segments.
- [ ] 4.5 Add the confirmation view + pre-filled dialog (`/spc/events/<id>/confirm/`: date, unit, ticked affected series, suggested magnitude, note) gated to `SPC_REVIEW_GROUPS` (default Physicist + Admin); verify via Django test client that confirm persists the event and a non-reviewer is denied.

## 5. Forecasting

- [ ] 5.1 Implement the fitters (`engine/forecast.py`): ARIMA grid p,q ≤ 2 with d ∈ {0,1} chosen by AIC within each d (drift on d=1), Holt damped ETS, Theil–Sen slope; verify a unit test on a synthetic linear-drift series ranks a trend-capable method first at both horizons.
- [ ] 5.2 Implement the rolling-origin backtest (5 and 20 working days, RMSE + 80 % interval score, ties to the simpler method) with selection persisted per series; verify a unit test on a stationary synthetic series keeps bounded-interval (non-differenced) candidates competitive and the persisted selection refreshes on segment change.
- [ ] 5.3 Implement Monte-Carlo crossing times (10,000 seeded paths × 90 days; per-level P(≤7 d), P(≤30 d), median and 5th-percentile dates for configured levels); verify ordered probabilities on a synthetic drifting output series and reproducibility with a fixed seed.
- [ ] 5.4 Implement red/amber state rules (P(action ≤7 d) ≥ 0.5 or two consecutive beyond action → red; P(action ≤30 d) ≥ 0.5 or P(early-warning ≤7 d) ≥ 0.5 or directional EWMA/CUSUM → amber), event resets, and the insufficient-data / no-forecast / not-forecast states; verify unit tests for each rule branch including reset-after-event and no-extrapolation-across-boundary.
- [ ] 5.5 Create `spc_nightly` (detached): full ingest pass → re-segment → forecast refresh → fleet stats → share scan → weekly snapshot; verify a run populates `SpcForecast` for all forecast-eligible series with ≥ tier-floor in-segment points and marks others insufficient.

## 6. Reporting and alerting

- [ ] 6.1 Implement the series chart view (`/spc/series/<id>/`: values, segments, limits, event markers, forecast band, crossing table, "explain this step" action) reusing `trend_engine` PNG rendering with opt-in event annotation; verify the view renders for a backfilled MPC series and a legacy archived report renders byte-identically (render-before/after comparison).
- [ ] 6.2 Implement the weekly review page (red/amber table, ranked candidates with coincidences, noise-changed, filtered summary, fleet heatmap) gated to `SPC_REVIEW_GROUPS`; verify the access-control test and that the confirm action deep-links into the 4.5 dialog.
- [ ] 6.3 Implement fleet deviation computation (geometry-only, robust median/MAD across active TrueBeams) into `FleetStat` and the heatmap; verify a seeded isocentre outlier ranks highest and MPC output/uniformity/centre-shift metrics are absent.
- [ ] 6.4 Implement red/amber notification emails with deep links, gated by `SPC_ALERTS_ENABLED`; verify shadow mode sends nothing (test) and enabled mode sends a summary containing the red series and its link.
- [ ] 6.5 Implement the monthly SPC section in the trend report pack (`trend_reports`/`render.py`): per machine red/amber summary, annotated charts, crossing tables, period event/adjustment ledger; verify a generated zip contains the section with a calibration annotation and the ledger row, and existing report outputs are unchanged elsewhere.

## 7. Validation and rollout

- [ ] 7.1 Build the retrospective validation suite (`spc_validate`): Check.xml re-baseline dates as change-point positive controls, Outback 6X and LA524 episodes flagged, LA512/LA414 outliers filtered, false-alarm rate defined on change-point candidates and red/amber states (< 1 per machine-month on stable geometry series), backtest table per method and horizon; verify the suite report meets these targets or documents the tuning changes made.
- [ ] 7.2 Start shadow mode: alerts off, weekly review live for physicists, start date recorded; verify computed states appear in the review and no email is sent.
- [ ] 7.3 Shadow sign-off after 4–6 weeks: record final tuned PELT/threshold values and the false-alarm observations; verify the tuning note exists and the configured values match it.
- [ ] 7.4 Enable alerts for the reviewer groups and register all schedules via idempotent `setup_spc_schedules` (`spc_ingest` 15-min, `spc_nightly` 01:00, weekly backtest selection, weekly review Mon 06:30, monthly SPC section after the archive); verify schedules exist and a dry end-to-end (synthetic breach in dev) produces review entry, email and report-pack row.
- [ ] 7.5 Update docs: AGENTS.md SPC operations section (commands, shadow toggle, schedules) and the QCPump-upgrade note for re-applying the runner override; verify the docs render the correct commands.
