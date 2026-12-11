# Tasks — spc-triage-recalibration

## 1. Phase 1a — band integrity

- [x] 1.1 Centre-out-of-band detection: predicate function (centre diff from UTI reference vs action band, percent bands converted at the reference, AND recent myQA verdicts pass) in the catalogue service; catalogue gains a `centre_out_of_band` integrity flag rendered like the existing flags. Verified: unit tests — passing-verdicts series flagged, failing-verdicts series not, percent bands converted at the reference. (Census v2 corrected the predicate: QATrack bands are reference-relative.)
- [x] 1.2 `fix_spc_bands` command: detection sweep → proposed corrections (reference and/or band per class, peer cross-check), dry-run default, `--apply` writes QATrack+ tolerances/references only, log to `pdf/`. Verify: command tests — dry-run writes nothing, apply writes, second apply is a no-op (idempotent).
- [x] 1.3 AGENTS.md: document `fix_spc_bands` + the offset-band class. Verify: `test_docs` green.

## 2. Phase 1b — state recalibration

- [x] 2.1 Warn = Nelson pattern only: `recompute.py` status gate drops bare `ewma_breach` from warn (EWMA stays persisted + drawn; nelson rules unchanged). Verify: unit tests — 8-point run warns, 2σ point warns, ewma-only breach stays ok, action unchanged for 3σ/CUSUM.
- [x] 2.2 Acute/chronic derivation at assembly time (clinical service helper): acute = status within last 3 sessions OR trending forecast state; chronic otherwise. Verify: unit tests on synthetic statuses.
- [x] 2.3 Forecast levels from validated clinical bands: `forecasting.py` resolves action/early-warning levels from the unit/test tolerance (percent conversion at current level; absolute as-is) with sigma fallback + provenance in the stored selection dict. Verify: unit tests — tolerance-derived levels, percent conversion, offset-band-flagged fallback.
- [x] 2.4 Prod recompute + `spc_amber_rate` re-measure after retuning; record in `scope.yaml` `dashboard.amber_rule`. Verify: census re-run shows warn ≤ ~400 on the MPC lane; amber rule re-confirmed within budget.

## 3. Phase 2 — sentinel tiers

- [x] 3.1 `scope.yaml` `review_tiers` (sentinel/diagnostic patterns per area) + `scope.py` loader with supporting-default. Verify: loader tests — census families classify as in Phase 0, unknown → supporting.
- [x] 3.2 Tier gates: machine-level clinical state = worst acute sentinel state; review headline = sentinel + supporting acute only (chronic queue separate); drift-sentinel matrix sentinel-only; diagnostic rows machine-page-only. Verify: test-client — inflection amber alone leaves the machine green; sentinel amber ambers it; review lists the acute set.

## 4. Phase 3 — surfaces

- [x] 4.1 Homepage status strip (permission-gated, cached dashboard context): fleet line "N quiet · <machine> <series> action (new) · M trend alerts", links to boards. Verify: test-client — quiet fleet reads "All quiet"; one action is the headline; non-chart users see nothing.
- [x] 4.2 Beam-status wall page `/spc/status/`: dark theme, per-machine rows, sentinel sparklines + forecast cones, engine state dots, auto-refresh, ≤ 1 s from cache. Verify: test-client render + perf test.
- [x] 4.3 Monthly governance page `/spc/governance/`: completion rates, pass rates, unreviewed counts, service events, sentinel trend counts, band-problem queue size — aggregates only, cached 1 h. Verify: test-client aggregates render.
- [x] 4.4 Fixes: `review.html` blocktrans coverage bug (+ assertion the number renders); homepage quick-link wording → clinical-board naming. Verify: tests green.

- [x] 4.5 Decommissioned machines out of every SPC surface (user directive 2026-12-11): the tolerance catalogue and the band tools (catalog rows / fix_spc_bands candidates) now apply the hidden filter (they were the last leak paths — LA414/LA512 junk reached the dry-run list); MPC-board leaf links exclude hidden units. Lookup stays inclusive by spec (the audit surface — retired lists AND units remain findable there). Verify: catalogue/band-queue prod checks show no hidden-unit rows; tests cover exclusion + active-unit presence.
  - Correction (same day): OBK15 entry removed — OBK is clinical (user). CST15/OBK15 verified to have no QATrack units, no SPC series, no test instances (legacy "Beam quality (kqqo) CST15/OBK15-*" test names only), so neither machine flows into the SPC at all; the CST15 hidden_units entry is retained as a guard. MPC BeamOutputChange data confirmed flowing separately per beam group (e.g. RFT26 6x = 1.01 % on 2026-12-10).

- [x] 4.6 Physics-review follow-ups applied (user sign-off 2026-12-11: "disable the data, fix all things like the rft output things, the fix band is fine"): (a) LA414/LA512 SPC series disabled at the data level (SPC tracking only — myQA history untouched, per AGENTS gotcha 13); (b) fix_spc_bands extended — percent bands propose a reference move only when recent scatter fits the action band (n≥5: RFT26 Output 6x qualifies, sd ~0.8%; LA224/317/524 monthly Output series scatter 3–4% in the LIVE list — review-only, process problem not stale reference); zero-width bands (PTW Farmer Sr-90) always review-only; (c) broad all-lane sweep for the same pathology beyond the clinical-area candidates: LA524/LA224 inflection series (tight absolute-band refs, applied), BCHC CT laser check marginal at 1.05 vs ±1.0 with non-passing verdicts = genuine flag left for physicists. Applied list logged to pdf/.

## 5. Phase 4 — deploy + verification

- [x] 5.1 Full SQLite-swapped pytest green; `openspec validate` clean; ruff/black clean.
- [x] 5.2 Playwright browser pass on the throwaway stack (homepage strip, wall page, governance page, review page composition; screenshots to `pdf/`).
- [x] 5.3 Phase deploy: code-only deploy + wsgi touch; run `fix_spc_bands` dry-run on prod and SAVE the proposal list for physics review (no `--apply` without explicit sign-off); recompute + amber re-measure; prod checks recorded in `pdf/`.

## Final physicist review notes (2026-12-11, closing record)

**Outcome.** MPC warn flood 1,598 → 177 (−89 %; every survivor Nelson-backed);
clinical machine state = worst acute sentinel only (9 of 14 pre-change ambers
were diagnostic-tier noise); review page splits acute headline vs chronic
band-problem queue; amber rule `limits_cusum_x2` re-confirmed within budget
(mean 2.73 %, populated-day worst 2.75 % vs 5/10 % budgets). New surfaces:
homepage status strip, `/spc/status/` wall, `/spc/governance/`.

**Band integrity — applied with physicist sign-off** ("fix all things like the
rft output things; the fix band is fine"): 10 reference corrections written by
`fix_spc_bands --apply` — 9 inflection-point series (LA524/LA224, ±99.9 → ±24.5
convention mismatch) and RFT26 Output 6x (914.296 → 1031.439; newly commissioned
machine, recent scatter 0.9 % fits the ±2 % band). Extended rule: percent bands
propose only when recent scatter fits the band (n≥5); zero-width bands never.

**Machine retirements.** LA414 + LA512: 1,180 SPC series disabled (data level;
myQA history untouched). Coast = CST15 (unit 1) hidden from every SPC surface —
the departmental alias resolved via myqa_centre_config.yaml ("CST not needed");
its MPC pump keeps feeding but nothing SPC-facing tracks it (disable option
open). Outback = OBK15 (unit 2) remains clinical and visible.

**Open physicist action items (review-only queue, nothing auto-writable):**
1. LA224 Output 10x / LA317 Output 10x / LA524 Output 6x — the LIVE monthly
   list itself scatters 3–4 % (band ±2 %); measurement-process review needed,
   then a deliberate reference/band decision (the pre-2024 process was tight,
   sd 0.5 %).
2. PTW Farmer Sr-90 "Avg Reading (120s)" — tolerance is zero-width (0,0,0,0);
   set a real tolerance in myQA/QATrack.
3. BCHC CT "Siemens Direct Laser Check 02 Y" — centre 1.05 mm vs ±1.0 mm action
   with failing verdicts: genuine marginal drift, service/adjustment call.
4. RFT26 Output 6x — reference now 1031.44; eyeball the next monthly result.

**Follow-ups.** (a) After the next Sunday 02:00 myQA setup, confirm the applied
references persist (hand-authored monthly lists — no clobber expected).
(b) Monday 02:00 weekly backtest re-stamps the last 18 old-style forecast
selections. (c) Forecast levels live fleet-wide: 98 tolerance-derived +
99 sigma-fallback stamped; 1,125 series below the model window derive as data
accrues. (d) spc-engine 7.3 shadow sign-off remains deferred (~2027-01).
