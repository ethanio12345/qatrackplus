# spc-engine rollout checklist (deploy-time steps for 7.2 / 7.3 / 7.4-enable / 7.6)

Everything implementable pre-deploy is implemented and tested (see tasks.md).
The remaining steps are gated on (a) the code deploy — parked by the user on
2026-12-03 — or (b) the 4–6-week shadow clock. This checklist is the
runbook for whoever executes them.

## 0. Pre-deploy state (already true)

- All migrations applied to prod DB (dev + prod share the DB).
- Prod data aligned under current semantics (7.7 + 3.17 records).
- `spc_validate` evidence captured (`pdf/spc_validate_report.md`, 2026-12-03).
- Alerts OFF by default (`SPC_ALERTS_ENABLED` unset in prod local_settings).

## 1. Deploy code (`bash deploy_to_prod.sh --code`)

1. Fetch + reset prod checkout to origin/develop, `uv sync`.
2. **Run migrations BEFORE restarting qcluster/Apache** (migrate-before-nightly
   ordering — AGENTS.md §SPC engine operations).
3. Restart qcluster + Apache.
4. Smoke: `/qatrack/spc/` serves, nav entry shows for `qa.can_view_charts`.

## 2. Task 7.2 — start shadow mode (immediately after deploy)

- [ ] Confirm `SPC_ALERTS_ENABLED` NOT set (alerts off).
- [ ] Run `manage.py setup_spc_schedules` (now safe: prod code has the task
      paths). Verify: `spc_ingest` */15, `spc_nightly` 01:00,
      `spc_backtest_select` Mon 02:00, `spc_review_snapshot` Mon 06:30.
- [ ] Write `pdf/spc_shadow_start.md` with the deploy date (the 7.2 "start
      date recorded") — the 04:00 mirror carries it to the drive.
- [ ] Verify physicists (SPC_REVIEW_GROUPS members) see the weekly review at
      `/qatrack/spc/review/` and computed red/amber states appear; confirm no
      email is sent (qcluster log: "SPC alerts disabled (shadow mode)").
- [ ] Shadow clock starts at the deploy date.

## 3. Task 7.3 — shadow sign-off (deploy date + 4–6 weeks)

- [ ] Re-run `manage.py spc_validate` weekly; keep each report (false-alarm
      rate becomes MEASURED once inferred candidates accrue — the 2026-12-03
      report was a vacuous pass: zero candidates existed post-realignment).
- [ ] Review Mon 06:30 snapshots on the drive; confirm the first-recompute
      candidate backlog is being bulk-dismissed sensibly (age buckets).
- [ ] Tune residual CUSUM wander (the 3.17 finding) and any PELT penalty
      drift; record the FINAL tuned values in a tuning note
      (`pdf/spc_tuning_signoff.md`) and mirror them into
      `qatrack/spc/engine/*` constants + scope config.
- [ ] Verify configured values match the tuning note (7.3 acceptance).
- [ ] Tick 7.2 + 7.3 in tasks.md; archive the change when 7.6 lands.

## 4. Task 7.4-enable — alerts on (only AFTER 7.3 sign-off)

- [ ] Set `SPC_ALERTS_ENABLED=True` in prod local_settings; recipients:
      `SPC_ALERT_EMAILS` explicit list, or leave unset to fall back to
      SPC_REVIEW_GROUPS members' emails.
- [ ] Synthetic-breach dry run in dev first (covered by
      `qatrack/spc/tests/test_schedules.py::TestDryEndToEnd`).

## 5. Task 7.6 — homepage card

- [ ] Add to `~/docker-homepage/config/services.yaml` under the QATrack+
      group: name "SPC Review", `href: /qatrack/spc/` (ping via the existing
      QATrack+ route config — the Django Host-header constraint applies).
- [ ] Reload the homepage config; verify the card renders.
- [ ] `curl -I` through Caddy on `/qatrack/spc/` → expect the login redirect
      (302 to the login page) once prod serves the SPC URLs.
- [ ] NOTE: do NOT add the card before the deploy — it would be a dead link.
