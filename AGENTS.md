# AGENTS.md

## Tooling

- **Python 3.12**. Dependencies managed with `uv`.
- **Lint:** `uv run ruff check <files>` (config in `pyproject.toml`, line length 120).
- **Format:** `uv run black --target-version py312 <files>`.
- **Pre-commit** (run locally with `uvx pre-commit run --all-files`): ruff (no auto-fix), YAML/TOML checks, django-upgrade (target 4.2), `manage.py check`. CI fails on these.
- **Django check:** `uv run python manage.py check`.
- **Always run ruff + black after editing Python files.**

## Commands

```bash
uv run ruff check .                    # lint
uv run black --target-version py312 .  # format
uv run python manage.py check          # Django system check
uv run pytest -x -m "not selenium"     # tests (CI uses this exact invocation)
uv run pytest qatrack/qa/tests/test_models.py::TestClass::test_method  # single test
uv run python manage.py runserver      # dev server
```

## Settings and database

- Settings chain: `qatrack/settings.py` → `qatrack/local_settings.py` (gitignored on production; committed in this dev env).
- `qatrack/local_settings.py` defines `DATABASES`. For SQLite dev/CI, copy from `deploy/sqlite/local_settings.py`.
- Production DB is PostgreSQL (`qatrackplus31`).
- The `readonly` DB alias is required — `settings.py` references it.
- `qatrack/test_settings.py` exists but pytest does **not** use it (`DJANGO_SETTINGS_MODULE=qatrack.settings` in pyproject.toml). Tests requiring specific overrides use `override_settings`.

## Testing

- `uv run pytest` (config in `pyproject.toml`); tests under `qatrack/<app>/tests/`.
- Selenium tests exist but are slow/require xvfb. Run without them: `-m "not selenium"`.
- No `conftest.py` — pytest-django auto-discovers the project via `django_find_project = true`.
- SQLite DB file `qatrackplus31` is created in the repo root if running with SQLite.

## Django app structure

| Directory | Purpose |
|-----------|---------|
| `qatrack/qa/` | Core QA: Test/TestList/TestInstance models, views, tasks, management commands |
| `qatrack/qatrack_core/` | Shared utilities, scheduling, homepage |
| `qatrack/accounts/` | Auth (custom backend in `accounts/backends.py`) |
| `qatrack/reports/` | PDF/report generation (WeasyPrint) |
| `qatrack/units/` | Linac/treatment unit models |
| `qatrack/service_log/` | Service log records |
| `qatrack/faults/` | Fault tracking |
| `qatrack/parts/` | Parts inventory |
| `qatrack/issue_tracker/` | Issue tracking |
| `qatrack/api/` | DRF REST API |
| `qatrack/attachments/` | File attachments |

Key files:
- `qatrack/qa/models.py` — Test/TestList/TestInstance/UTC/UTI models.
- `qatrack/qa/tasks.py` — django-q scheduled tasks (myQA import entry point).
- `qatrack/myqa_import.py` — myQA import engine (see below).
- `qatrack/qa/management/commands/` — all Django management commands.

## myQA import system

Built around **dynamic TaskName discovery** — no hardcoded importer classes.
Everything is driven by what's in the myQA database (SQL Server, accessed via `pymssql`).

### Key concepts

- `qatrack/myqa_import.py` is the engine. `slugify_name()` produces bare slugs (no list prefix) so the same condition across tasks shares one Test via `TestListMembership`.
- Slugs are derived from **raw** condition names; `enrich_test_name()` applies human-readable naming + YAML overrides (`myqa_name_overrides.yaml`) for display only.
- `compute_multi_flags(conn, taskname)` must be computed at **TaskName level** and passed to extractors via `multi_override`. Computing per-session causes silent data loss.
- One TestList per TaskName (D1). One TestListInstance per session, aggregating all execution types (D4). Tests shared by condition name (D2). No tolerances set during setup (D3).
- `import_session()` creates a `{list_slug}_taskid` TestInstance storing the myQA TaskExecutionId for dedup.
- **Valueless sessions are skipped.** A session where `extract_all_types` returns rows but every condition's value is NULL (started/finished in myQA without entering readings) is skipped as `skipped_empty` — QATrack+ is a read-only duplicate, so no value = no TLI. (The guard checks for any non-null value across all extractors, not just non-zero rows.)
- **Energy-inapplicable sessions are skipped too.** `unit_energy_caps` in `myqa_centre_config.yaml` declares the beam energies per unit (e.g. LA317/LA224/LA524 have no electrons); `import_session` drops out-of-caps conditions (`skipped_inapplicable`) and a session whose conditions are *all* out-of-caps imports nothing.
- **`*_taskid` TestInstances are auto-approved** (Approved status, `requires_review=False`) — they are dedup metadata, not clinical data.
- **TLIs auto-approve when all tests pass.** After `bulk_create`, `import_session()` calls `tli.auto_approve(internal_user)`, which applies the Default AutoReviewRuleSet (`ok`/`tolerance`/`no_tol`/`not_done` → Approved) and marks the TLI reviewed iff every test is within tolerance. Any `action` (out-of-tolerance) or commented test leaves it unreviewed.
- `MYQA_DB_SETTINGS` is read lazily inside `get_connection()` (`_myqa_db_settings()`), so `myqa_import` imports cleanly in environments that don't configure `MYQA_*` (e.g. the test suite, which mocks the connection).

### Management commands

| Command | Purpose |
|---------|---------|
| `setup_myqa_tests` | Discover TaskNames + create TestLists/Tests/UTCs/UTIs. `--dry-run` to preview. |
| `import_myqa --days N` | Import sessions. `--task-name` for single TaskName. |
| `clear_myqa_data --yes` | Delete all myQA-sourced data in FK-safe order. |
| `import_old_qatrack --file` | Restore old QATrack+ backup (Solid Water, MPC, CatPhan). |
| `approve_myqa_taskids` | Set all `*_taskid` TestInstances to Approved (dedup metadata). Idempotent. |
| `auto_approve_tlis` | Bulk auto-approve TLIs where all tests pass (Default AutoReviewRuleSet). Idempotent. |
| `delete_empty_tlis` | Delete valueless TLIs (real tests but all values NULL); cascades TIs; recomputes `last_instance`. Idempotent. |
| `clear_stale_due_dates` | Frequency-aware (`max(180d, 3× nominal_interval)`) → `due_date=None` + `auto_schedule=False` on stale UTCs. `--linacs-only`, `--apply`. Idempotent. |
| `set_angular_wraparound` | Set angular tests (gantry/collimator/couch/etc.) to `type=wraparound` [0,360] + re-evaluate `pass_fail`. Idempotent. |
| `setup_myqa_setup_schedule` | Register a weekly django-q Schedule that runs `setup_myqa_tests` (Sunday 02:00 local time, cron `0 2 * * 0`) so new unit↔TaskName combos are picked up automatically. Idempotent. |
| `skip_inapplicable_myqa_tests` | Flag junk TestInstances: beam energies a unit doesn't have (per `unit_energy_caps`) and/or `--constant-readings` placeholder series (constant review-blocking readings in unreviewed sessions, per (unit,test,list); count-type metrics excluded), then re-run auto-approval. Also deactivates UTIs (`--deactivate-utis`), UTCs (`--deactivate-utcs --units 4,5`, or `--deactivate-list-utcs "<list>"` for retired lists), and force-closes leftover unreviewed sessions on decommissioned units (`--force-close-unreviewed --units 4,5`). `--no-scan` runs ancillary actions only. Dry-run by default; `--apply`. Idempotent. |
| `flag_unperformed_utis` | Report active UTIs a unit has never performed but peers have (mis-assignment assessment). CSV report; `--deactivate` for reviewed batches. Idempotent. |
| `fix_myqa_onesided` | Re-evaluate historical instances of one-sided myQA conditions from their own source executions (multi-step sessions via TaskName-level multi flags; value-less instances reprocessed for their band/reference only). Dry-run by default; `--apply` saves via `ti.save(update_fields=..., calculate_pass_fail=False)` and never touches UTIs (the next 03:37 import refreshes those). Log to `pdf/`. |
| `setup_mpc_tests` | Create MPC test lists/tests/UTIs/UTCs from the machine TDS shares (or a converter-built tree via per-machine `root_override`). Slugs mirror qcpump's convention exactly; tolerances from each machine's Results.csv thresholds. `--dry-run`, `--machines`. Idempotent. |

### MPC → QATrack+ pump (QCPump)

Varian MPC results import via off-the-shelf QCPump, headless: user systemd
timer `qcpump-mpc.timer` (every 15 min) → `~/qcpump-runner/run_mpc_pump.py`
(one pump instance per machine share; configs in `~/.config/qcpump/pumps/`).
Lists are per template family and shared across units — other units' beams
autoskip (`not_done → Approved`), and every MPC test carries the Default
AutoReviewRuleSet so passing TLIs auto-review. Full operations, failure modes,
backfill and LA512 xlsx-archive converter procedures:
[`docs/mpc_pump_runbook.md`](docs/mpc_pump_runbook.md). A leaf-only subclass
(`LeafOnlyMPCPump`, SPC engine) additionally feeds individual MLC leaf rows to
`MPC Leaf Checks: Collimation Devices` — see the runbook's "Leaf-only pump"
section (that list is invisible to every report selection rule by design).

### Operational workflow

```bash
uv run python manage.py clear_myqa_data --yes
uv run python manage.py setup_myqa_tests --dry-run
uv run python manage.py setup_myqa_tests
uv run python manage.py import_myqa --days 90
uv run python manage.py import_myqa --days 3650
```

### Scheduling

`qatrack.myqa_import.import_myqa_results(META)` is the django-q entry point.
`META` accepts `task_name` (str|None) and `days` (int).
`qatrack.qa.tasks.import_myqa_all()` is the higher-level wrapper called from management commands.

`qatrack.qa.tasks.run_setup_myqa_tests(META)` is the django-q entry point for
weekly **setup** (creates TestLists/UTCs/UTIs for new unit↔TaskName
combinations). It spawns `manage.py setup_myqa_tests` as a detached process
because setup takes minutes and would otherwise exceed qcluster's 60 s
timeout. Register its Schedule (cron `0 2 * * 0`, Sunday 02:00 **local
time** — django-q2 croniter uses `settings.TIME_ZONE`, not UTC) with
`setup_myqa_setup_schedule`. Without this, a newly-commissioned unit (e.g.
RFT26) accumulates myQA data that the daily import can't ingest because no
UTCs exist yet — `import_session` rejects every session with
`"No UTC for unit X / list Y"` until `setup_myqa_tests` runs.

### Current data state

The production DB has already been cleaned up via the one-off commands above, so
re-running them is a no-op: valueless TLIs have been purged (`delete_empty_tlis`),
all `*_taskid` TIs are Approved, passing TLIs are auto-reviewed, stale UTCs have
no due date (`clear_stale_due_dates`), and angular tests use wraparound
(`set_angular_wraparound`). TLIs remaining unreviewed are ones with genuine
out-of-tolerance (`action`) or commented tests.

### Gotchas (prevent regressions)

1. **`multi` flag must be TaskName-level, not per-session.** `compute_multi_flags()` computes once per batch; passed to all extractors via `multi_override`. Extractors that use it: `extract_numeric`, `extract_profile`, `_extract_pattern_b`, `extract_vmat`, `extract_winston_lutz`.

2. **Discover functions must return `[]` when no data exists** for that execution type. `_discover_pattern_b_conditions` and `discover_winston_lutz_conditions` previously returned full metric lists, creating spurious tests in unrelated TestLists.

3. **VMAT "Normalization Value" is never prefixed** by test-step name, even when `multi=True`. `discover_vmat_conditions` emits it unprefixed (shared Test).

4. **Duplicate TaskNames in myQA** (e.g. `"Dosimetry - Monthly QA"` vs `"Dosimetry - Monthly QA (1)"`) are a myQA data issue. Each gets its own TestList.

5. **Naive datetime RuntimeWarnings** from myQA are harmless (Django auto-converts with `USE_TZ=True`).

6. **Wraparound (angular) values are per-Test DATA config, not auto-detected.** Circular angles (gantry/collimator/couch/table) use `Test.type='wraparound'` + `wrap_low`/`wrap_high`, evaluated by `difference_wraparound()` in `qatrack/qa/models.py`. Until `set_angular_wraparound` was run, every angular test here was `type=simple` (0 used wraparound), so 0.1° vs 359.9° showed as 359.8° apart. **New angular tests must be set to wraparound manually** (or re-run `set_angular_wraparound`, which matches by name and is idempotent).

7. **qcluster runs as `www-data` with `Q_CLUSTER['timeout'] = 60`.** Never do long work inline in a django-q task — it's killed at 60 s. Long jobs (e.g. the QA PDF renders) must `spawn manage.py …` as a detached background process and return immediately (see "Linac QA report archive"). django-q workers import task code fresh per run, so code changes need **no qcluster restart** (a restart is only needed for `Q_CLUSTER` setting changes).

8. **`pdf/` folder is chmod 0o777** by `default_out_dir()` so both `www-data` (qcluster) and admins can write to it regardless of who created it first.

9. **Running pytest requires SQLite.** The dev `local_settings.py` points at the shared production PostgreSQL cluster (no `CREATE DATABASE` permission). Before running tests: `cp deploy/sqlite/local_settings.py qatrack/local_settings.py`, run pytest, then restore the production `local_settings.py`.

10. **`uv.lock` is gitignored but still tracked** (it was tracked before the ignore line was added). `pyproject.toml` is the source of truth for dependencies; production runs `uv sync` on deploy, which regenerates `uv.lock` locally.

11. **`Tolerance.save()` overwrites `name` with `%.3f` / `%.2f%%` formatting** via `qatrack/qa/models.py:get_tolerance_name`. Distinct small numeric values (e.g. `warn=3e-06` vs `warn=5e-06`) truncate to the same name and hit the `Tolerance.name` UNIQUE constraint, which previously crashed the entire session import. `_get_or_create_tolerance` in `qatrack/myqa_import.py` now wraps `save()` in a savepoint and falls back to a name-based lookup on `IntegrityError` so the import continues. Don't reintroduce the bare `get_or_create`.

12. **Energy caps are enforced at two levels — don't bypass either.** `unit_energy_caps` in `myqa_centre_config.yaml` declares the beam energies each unit actually has. `import_session()` drops out-of-caps conditions (`skipped_inapplicable`) and only links **active** UTIs, and `setup_myqa_tests` skips creating UTIs for out-of-caps tests. Historical junk is cleaned by `skip_inapplicable_myqa_tests` (marks TIs `skipped=True`, pass_fail `not_done` → Default AutoReviewRuleSet maps to Approved, so flagged TIs no longer block review; sessions whose only blocker was junk auto-approve). When classifying names, remember "MV Imager" is not an energy and enriched step prefixes like "1.18" must not read as 18 MeV — `classify_test_energy()` guards both with regex lookbehinds.

13. **Empty caps = decommissioned, and history is sacred.** A unit with `photons: []` / `electrons: []` (LA414, LA512) is fully decommissioned: the empty caps block all future energy imports, but `skip_inapplicable_myqa_tests` deliberately does **not** flag its historical readings (real data on real former beams — it must stay comparable), and the session queue is closed with `--force-close-unreviewed --units 4,5` instead. Never "fix" a decommissioned unit's backlog by mass-skipping its history. Also remember: `bulk_update()` does **not** update `auto_now` fields like `modified` — audit such changes by comment/status, not by timestamp.

### Browser checks (Playwright)

Real-browser verification of SPC web surfaces: `uv pip install playwright` +
`uv run playwright install chromium` (one-off), then drive a throwaway stack —
**never** the production DB: create a scratch settings module (inherit
`qatrack.settings`, override `DATABASES` to a temp sqlite, `DEBUG=True`,
`ALLOWED_HOSTS`, `FORCE_SCRIPT_NAME=None`, and re-pin
`TEMPLATES[0]["OPTIONS"]["debug"] = True` because settings.py pins it from the
inherited DEBUG at import time, which silently enables the cached template
loader), `migrate` + seed via `qa_utils.create_*`, run
`DJANGO_SETTINGS_MODULE=<scratch> manage.py runserver 127.0.0.1:8123
--noreload`, and drive it with `playwright.sync_api` (login form, pre-filled
dialog, confirm flow, screenshots into `pdf/`). Delete the scratch module and
sqlite afterwards; the 4.5 session (`spc_confirm_dialog_*.png`) is the worked
example. Test-client coverage still lives in `qatrack/spc/tests/`.

## Sharing with another centre

The myQA import system is portable across centres. The three-change
portability programme (`myqa-centre-config-externalisation`,
`myqa-centre-onboarding`, `myqa-centre-trust-and-ops`) externalises every
centre-specific value to YAML, adds an interactive bootstrap command, and
ships a deployment guide.

**New centre onboarding:** see [`docs/myqa_deployment_guide.md`](docs/myqa_deployment_guide.md) for the
step-by-step from `git clone` to confident clinical use. The TL;DR:

```bash
git clone <repo> && cd qatrackplus
cp qatrack/local_settings.example.py qatrack/local_settings.py   # fill in MYQA_*, TIME_ZONE, DATABASES
uv sync && uv run python manage.py migrate
uv run python manage.py myqa_doctor              # validate preconditions
uv run python manage.py bootstrap_myqa_centre    # interactive two-phase onboarding
uv run python manage.py import_myqa --days 90    # backfill
uv run python manage.py myqa_validate --days 90  # diff vs myQA
uv run python manage.py setup_myqa_setup_schedule  # weekly auto-setup
```

**Three centre-config files** (edit these, not the Python code):

| File | Purpose |
|---|---|
| `qatrack/qa/management/commands/myqa_device_map.yaml` | `unit_number → myQA RadiationDeviceName` |
| `qatrack/qa/management/commands/myqa_centre_config.yaml` | network name, multi-site list, device-class rules, linac unit-type allowlist, optional frequency overrides |
| `qatrack/qa/management/commands/myqa_name_overrides.yaml` | myQA condition-name → descriptive display-name overrides |

**Latent bug fixed by Change A:** the pre-refactor
`create_myqa_units.py` classified linacs by unit-number range, which
mis-classified RFT26 (then unit 437 — renumbered to 9 on 2026-12-01 to sit
with the other linacs) as `Audit / Safety / Security` because
435-441 was a Safety range. The new name-pattern classification correctly
identifies RFT26 as `Treatment LINAC`. `LINAC_UNIT_TYPE_NAMES` in
`reports/qa_selection.py` now includes `"Treatment LINAC"` so
myQA-created linacs are visible to `clear_stale_due_dates --linacs-only`
and the linac QA PDF archive.

For the operational scripts reference (clear_stale_due_dates,
set_angular_wraparound, etc.), see
[`docs/myqa_operational_scripts.md`](docs/myqa_operational_scripts.md).

## OpenSpec

```bash
openspec list --json
openspec status --change "<name>" --json
openspec instructions apply --change "<name>" --json
```

Active and archived changes under `openspec/changes/`. **Active changes:**
`mpc-daily-qa-integration` (MPC QCPump integration) and `spc-engine` (SPC engine).
Design docs for the myQA redesign live in the archive at
`openspec/changes/archive/2026-07-09-myqa-dynamic-taskname-import/`; the linac
QA archive design is at `openspec/changes/archive/2026-07-09-linac-qa-report-archive/`;
the centre-portability programme (3 changes) lives at
`openspec/changes/archive/2026-08-07-myqa-centre-{config-externalisation,onboarding,trust-and-ops}/`.

Two older changes (`myqa-complete-coverage`, `fix-myqa-importers`) were
**archived without syncing their delta specs** — they describe the superseded
hardcoded importer-class architecture (pre-dynamic-redesign) and must not be
re-synced. The completed current-architecture changes were synced, so
`openspec/specs/` holds the authoritative capability specs:

| Original (dynamic redesign) | Linac QA archive | Centre portability programme |
|---|---|---|
| `dynamic-taskname-discovery` | `linac-qa-archive` | `myqa-centre-config` |
| `multi-type-session-import` | `daily-qa-bundle-report` | `myqa-bootstrap-command` |
| `myqa-device-expansion` | `qa-suite-selection` | `myqa-doctor-validation` |
| `myqa-dosimetry-tolerances` | `qc-pdf-reports` | `myqa-validation-diff` |
| `old-db-restore` |  | `myqa-deployment-documentation` |
| `myqa-state-aware-import` |  |  |

alongside the historical `myqa-sync` and `descriptive-test-names` specs.

## Linac QA report archive

Periodic PDF record-keeping for linac QA (see `openspec/changes/linac-qa-report-archive/`).

| What | Where |
|------|-------|
| UTC selection rule | `qatrack/reports/qa_selection.py` (`select_archive_utcs`, `previous_month_window`, `LINAC_UNIT_TYPE_NAMES`) |
| Archive (per-UTC PDF → zip → email) | `qatrack/reports/qa_archive.py` (`generate_archive`, `render_utc_pdf`, `email_archive`, `copy_to_mirror`, `email_report_pack`) |
| Daily QA bundle (constancy physics tests) | `qatrack/reports/qc/daily_bundle.py` (`generate_daily_bundles`, `resolve_current_daily_constancy_utc`) |
| Trend/compliance scope (LA317/ExacTrac excluded) | `qatrack/reports/qc/scope.py` |
| Trend/SPC engine (LJ charts, z-flags, CUSUM, drift) | `qatrack/reports/qc/trend_engine.py` |
| Trend reports (daily + periodic tiers) | `qatrack/reports/qc/trend_reports.py` (`generate_trend_reports`) |
| Compliance report (overdue/backlog/instruments/MPPG 8.b) | `qatrack/reports/qc/compliance.py` (`generate_compliance_report`) |
| Chart-link helper + templatetag | `qatrack/reports/chart_links.py`, `qatrack/reports/templatetags/chart_links.py` |
| Management commands | `archive_linac_qa`, `daily_qa_bundle`, `trend_linac_qa`, `qa_compliance_report`, `setup_qa_report_schedules` |
| django-q entry points | `qatrack/reports/tasks.py` (`run_linac_qa_archive`, `run_daily_qa_bundle`, `run_trend_linac_qa`, `run_qa_compliance_report`) |
| Daily-constancy UTC override | `qatrack/reports/daily_constancy_override.yaml` (optional, `{unit_name: utc_pk}`) |

### Trend & compliance workflow (added 2026-10)

```bash
uv run python manage.py trend_linac_qa --cadence daily --dry-run          # preview units
uv run python manage.py trend_linac_qa --cadence daily --units "LA524"    # one unit
uv run python manage.py trend_linac_qa --cadence periodic                 # monthly roll-ups
uv run python manage.py qa_compliance_report --dry-run                    # section row counts
uv run python manage.py qa_compliance_report                              # full PDF + CSVs
```

Scope: LA317 (ExacTrac — a TrueBeam STx, not an Ethos) and `5.Tmt.ET*` lists excluded
from trend/compliance reports (see `qatrack/reports/qc/scope.py`; the SPC engine does
NOT inherit this exclusion — LA317 is in SPC scope). Daily tier skips units with no data in 90
days. SPC uses baseline mean/σ + z-flags + CUSUM + drift; tolerances always
come from the configured QATrack+ `Tolerance` objects (MPPG 8.b is the framing
reference, not a hardcoded source). Tests:
`qatrack/reports/tests/test_trend_compliance.py`.

### Operational workflow

```bash
uv run python manage.py archive_linac_qa --dry-run --window lastmonth      # preview selection
uv run python manage.py archive_linac_qa --window lastmonth --out-dir /tmp/qa  # render to zip
uv run python manage.py setup_qa_report_schedules --email-group physicists    # register monthly Schedules
```

### Output + mirror

By default zips are written to the `pdf` folder (`<repo>/pdf`, overridable via
`QA_REPORTS_OUT_DIR`) and **also copied** to the network drive under
`/mnt/oncology_d/Physics Data/4. Software/QATrackPlus/Reports/<family>`
(Windows `P:\4. Software\QATrackPlus\Reports\<family>` — one subfolder per
report family, routed by `mirror_subdir`) so physicists can retrieve them
without logging into the server. The mirror copy is best-effort (non-fatal if
the drive is unmounted); override or disable via the `QA_REPORTS_MIRROR_DIR`
setting.

### Scheduling

Two django-q `Schedule` rows (cron `0 7 1 * *`, 1st of month 07:00) drive the
monthly cadence covering the previous calendar month, mirroring the myQA
Schedule #7 pattern. Register them with `setup_qa_report_schedules`. By default
no email is sent; pass `--email-group <group>` to also email. Both entry points
accept `META` (`{"window": ..., "email_group": ..., "out_dir": ...}`) or direct
kwargs (`window`, `email_group`, `out_dir`).

**Long renders run detached.** The render takes ~40-45 min (WeasyPrint on the
daily-constancy suites), far exceeding `Q_CLUSTER['timeout']` (60 s). The
django-q entry points therefore `spawn manage.py archive_linac_qa /
daily_qa_bundle as a detached background process` and return immediately;
the command does the render + mirror + (optional) email and logs to
`<repo>/pdf/{linac_qa_archive,daily_qa_bundle}.log`. No qcluster restart is
needed for code changes (workers import the entry point fresh per task).
Requires the `croniter` dependency for cron schedules.


## SPC engine operations

The SPC engine (change `spc-engine`) tracks mean-shifts in QA series:
ingestion → segmentation (PELT, settle-then-freeze baselines) → signals →
events → forecasting (red/amber) → review surfaces (overview `/spc/`,
weekly review `/spc/review/`) → notifications. Design/artifacts in
`openspec/changes/spc-engine/`.

### Clinical boards (change `spc-clinical-boards`)

The presentation layer over the engine, split into two lanes by
`dashboard.lanes` in `scope.yaml` (clinical vs MPC — declarative, unknown
areas default to clinical) with the MPPG 8.b vocabulary on clinical
surfaces and machine-threshold language on MPC ones:

| Surface | URL | Notes |
|---|---|---|
| Clinical dashboard | `/spc/` | class cards with clinical counts, machine × sentinel matrix, per-machine clinical board; context cached 10 min (count-validated, `?fresh=1` rebuilds) |
| MPC beam-check board | `/spc/mpc/` | machine × energy groups, engine states + trend alerts ONLY (never clinical vocabulary); machine-threshold chart links |
| Unit representative board | `/spc/unit/<pk>/` | per-energy × instrument EWMA levels, innovations, common mode, array-vs-MPC agreement |
| MLC leaf bank | `/spc/unit/<pk>/leaf-bank/` | bank × position heat map of latest residuals, drill-down to leaf charts (D11 on-the-fly, ≤ 1 s for 360 leaves) |
| Weekly assessment | `/spc/review/` | clinical red/amber + source + durations + coverage row; reviewer-gated; NO sign-off control |
| Tolerance catalogue | `/spc/tolerances/` | per-unit bands with integrity flags + MPPG 8.b reference column (cached 12 h) |
| Series lookup | `/spc/lookup/` | every tracked series (retired lists included) with per-series CSV export |

Every assembled surface serves from the shared cache (10 min TTL,
count-validated, `?fresh=1` rebuilds) — interactive review actions
invalidate their scope (bulk dismiss clears the review caches);
series-chart PNGs cache by data version (12 h); homepage nav trees by
user+groups (1 h).

**Amber rule (design D3):** the daily statistical amber rule is
`limits_cusum_x2` (two consecutive beyond-limits/CUSUM sessions), measured
against the budget (mean ≤ 5% of eligible daily series per data-day,
populated-day worst ≤ 10%) and recorded with rate + date under
`dashboard.amber_rule` in `scope.yaml`. Re-measure with `spc_amber_rate
--days 180` after any spc-engine 7.3 CUSUM retuning; the clinical service
(`services/clinical.py`) reads the record via `scope.amber_rule()`.

**MPPG 8.b catalogue:** `/spc/tolerances/` (tasks 1.8–1.10) lists every
(unit, test) band with integrity flags (missing/zero-width/one-sided/peer
mismatch/type mismatch) and a reference column from
`qatrack/spc/mppg8b_reference.yaml` (centre-editable, last-match-wins).

**One-sided myQA limits (Phase 1):** `fix_myqa_onesided` (dry-run by
default) re-evaluates historical instances of one-sided conditions from
their own source executions; the 2026-12-08 backfill corrected 552
verdicts and `myqa_validate` reports 0 tolerance diffs.

### Commands

| Command | Purpose |
|---|---|
| `spc_sync_series` | registry sync from scope config (idempotent) |
| `spc_backfill --apply --no-recompute` | point ingestion (fast, idempotent) |
| `spc_ingest` | 15-min watermark-polling tick (the scheduled path) |
| `spc_run_nightly` | 3.16 pass: incremental ingest + verification slice |
| `spc_nightly` | the orchestrator: wraps `spc_run_nightly` + forecast refresh + red/amber digest + fleet stats + Check.xml share scan |
| `spc_recompute_all` (`--limit`, `--budget-min`) | MANUAL full alignment tool — **never scheduled** |
| `spc_scan_mpc_checkxml` | Check.xml re-baseline import → confirmed events |
| `spc_infer_candidates` | boundary-coincidence inference → candidate events |
| `spc_validate` | retrospective validation report → `pdf/spc_validate_report.md` (read-only) |
| `spc_review_snapshot` | review page → `pdf/spc_review_snapshot.html` (drive mirror) |
| `spc_coverage` | read-only per-area census of unanalysed readings (ingest catch-up verification, design D12) |
| `spc_amber_rate` | read-only measurement of the candidate daily amber rules against the D3 budget; re-run after any CUSUM retuning or the Phase 0 catch-up |
| `fix_spc_bands` | detect series whose stable centre sits beyond their action band while myQA verdicts pass (stale/convention-mismatched references) and propose reference corrections; percent bands propose only when recent scatter fits the band (n≥5 — a scattered live process stays review-only), zero-width bands always review-only; dry-run by default, `--apply` writes QATrack+ references only. Log to `pdf/`. |
| `spc_backtest_select` | weekly FULL backtest + model re-selection |
| `setup_spc_schedules` | register ALL schedules idempotently (see below) |
| `spc_align_state.sh` / `spc_realign_state.sh` | one-off full alignment scripts (fix rounds) — not part of operations |

### Schedules (`setup_spc_schedules`, idempotent)

`spc_ingest` every 15 min; `spc_nightly` 01:00 daily; `spc_backtest_select`
Mon 02:00; `spc_review_snapshot` Mon 06:30. The monthly SPC trend-pack
section needs NO schedule of its own: it rides the existing **Periodic
Trends Monthly** pack (1st of month 08:00, `setup_qa_report_schedules`)
because `generate_trend_reports` defaults `include_spc` on for the periodic
tier. Register only AFTER the code deploy — prod's qcluster runs the old
checkout and would ImportError on the new task paths.

### Shadow mode / alerts

Alerts are OFF by default (`SPC_ALERTS_ENABLED` False): red/amber states are
computed nightly and visible in the weekly review, but nothing is emailed.
To enable after shadow sign-off: set `SPC_ALERTS_ENABLED=True` in prod
`local_settings.py`; recipients are `SPC_ALERT_EMAILS`, falling back to the
email addresses of active members of `SPC_REVIEW_GROUPS`. Record the shadow
start date at deploy (AGENTS note + `pdf/spc_shadow_start.md`); sign-off
(7.3) records the final tuned PELT/threshold values after 4–6 weeks.

### Invariants & gotchas

- **Migrate before nightly**: migrations MUST land before any nightly run
  loads new model columns (a deploy that adds a column and restarts qcluster
  before `migrate` makes the next tick crash-loop until migrated).
- **Settle counts**: σ comes from the segment's first `settle` clean points
  (`TIER_SETTLE` in `engine/baselines.py`, default 60; scope-config override
  `defaults.settle_points`); limits are centre ± 3σ (3.17 basis — MPC daily
  data is autocorrelated, so the published I-MR 2.66σ basis was superseded).
- **Verification slice**: the nightly fully re-segments `SPC_VERIFY_FRACTION`
  (default 1/14 → ≈5 min/night) of the registry, never-verified first, inside
  `SPC_NIGHTLY_BUDGET_MINUTES` (default 45). Frozen baselines +
  diff-limited writes make a stable series a zero-write no-op.
- **~3,000 enabled series have no segments** (no data yet, or too few points
  for a baseline, e.g. monthly tests with < settle points) — expected, not a
  fault; they render "insufficient"/"not forecast".
- **Plausibility windows must match the value CONVENTION** (scope.yaml,
  matchers are first-match-wins — specific matchers go before generic ones).
  Absolute-scale readings (output ≈100 %, flatness ratio-%, jaw positions mm,
  chamber currents pA, CT HU, MRI frequency Hz) need wide absolute windows;
  delta/percent-change readings get tight symmetric ones. Delta windows on
  absolute data silently reject EVERY reading — 402 series lost their whole
  history this way before the 2026-12-04 repair (re-runnable pattern:
  `spc_sync_series` then re-apply `_physical_range_ok` to stored points and
  `recompute_series`; logs: `pdf/spc_plausibility_repair*.log`).
- **Watermarks**: a series whose `new_instances_queryset` is empty but which
  holds points (backfilled, then the instances were skipped/emptied by myQA
  cleanup) stamps `last_watermark` from its newest held point on the next
  visit; zero-point series stay unstamped so backdated catch-up entries are
  never missed. Ingest is dedup-first: already-covered instances are never
  rebuilt and never re-trigger PELT.
- **QCPump cycles take ~25 min** vs the 15-min tick: a tick that exits
  after finding nothing (or partway, on the file lock) is normal; the next
  tick catches up via watermarks.
- **Review snapshots** (`spc_review_snapshot`, Mon 06:30) land in `pdf/`
  and reach the physics drive via the 04:00 `mirror_artifacts.sh` cron.
- **QCPump upgrade note**: the leaf-only runner override
  (`~/qcpump-runner/leaf_pump.py` + the `PUMP_CLASSES` mapping in
  `run_mpc_pump.py`) is NOT in git — after any QCPump package upgrade,
  re-check the subclass against upstream signature changes and re-apply
  from the runbook's "Leaf-only pump" section if the runner is overwritten.
- **Chart rendering isolation**: the SPC renderer uses
  `matplotlib.figure.Figure` + Agg directly (never pyplot) so the legacy
  `trend_engine` output stays byte-identical; a regression test guards this.


## Ruff config

- Selects: `E, F, I, UP, DJ`.
- Ignores: `E501` (line length), `E741`, `DJ001`, `DJ006`, `DJ007`, `DJ008`, `UP031`.
- Excludes: `fixtures/`, `migration_data/`, `migrations/`, `south_migrations/`, `node_modules/`, `media/`, `static/`, `*tmp*`.

## Production deployment

- **Dev repo**: `/home/bchcphysics/Github/qatrackplus` (git clone, `develop` branch).
- **Production**: `/home/bchcphysics/web/qatrackplus` (git clone of same `origin/develop`).
- **Shared database**: Both dev and prod use the same PostgreSQL database
  (`qatrackplus31`). Running `manage.py` from either repo modifies the
  production database.
- **Deploy script**: `bash deploy_to_prod.sh` — fetches latest `origin/develop`,
  resets production, runs `uv sync`, restarts qcluster + apache.
  - `--first` for initial setup (recreates venv if root-owned).
  - `--code` for code-only deploys (skip deps/restart).
- **Scheduled task**: django-q Schedule #7 ("myQA Daily Import") runs
  `import_myqa_results({"days": 2})` daily at ~03:37 UTC. This is the **bulk
  data ingestion** from myQA (the data source for everything else) — not to be
  confused with the two monthly **PDF report** schedules ("Linac QA Archive
  Monthly" and "Daily Constancy PDF Bundle (Monthly)", cron `0 7 1 * *`), which
  render reports from already-imported data.
- **Pipeline command**: Run `/myqa-pipeline` in opencode for the full
  clear -> setup -> import -> deploy workflow.
- **Restart script**: `bash restart_qcluster.sh` — kills all stale qcluster
  processes and restarts the systemd service cleanly.

### Output mirroring

All produced artifacts (PDFs, report zips, query CSVs, operational logs) are
mirrored to the physics data drive so physicists can retrieve them without
logging into the server. Layout under
`/mnt/oncology_d/Physics Data/4. Software/QATrackPlus/`:

| Mirror path | Contents |
|---|---|
| `Reports/linac_qa_archive/` | monthly linac QA archive zips |
| `Reports/daily_qa_bundle/` | daily QA (constancy + MPC) report zips |
| `Reports/trends/` | daily/periodic trend zips |
| `Reports/compliance/` | QA compliance zips |
| `Reports/pdf/` | catch-all mirror of the repo `pdf/` folder (query CSVs, run logs, ad-hoc exports) |
| `Reports/logs/` | qcpump-runner operational logs |
| `Backups/` | DB backups (backup.sh rotation) |

Mechanism: report zips copy at write time via `copy_to_mirror`, which routes
by zip-name prefix into the matching `Reports/` subfolder (`mirror_subdir` in
`qatrack/reports/qa_archive.py`), and `mirror_artifacts.sh` (cron daily 04:00,
after backup.sh) rsyncs `pdf/` as a catch-all — drop any query/export output
into `pdf/` and it reaches the drive within a day. Best-effort; non-fatal when
the drive is unmounted. Historical zips from the drive root have been moved
into `Reports/` (byte-verified); only non-report software zips remain in root.
