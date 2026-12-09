# SPC Triage Recalibration — Change Plan

**Change name:** `spc-triage-recalibration`
**Schema:** spec-driven
**Date:** 2026-12-09
**Origin:** explore session — dashboard-adoption review grounded in saved artifacts
(`pdf`-mirrored HTML saves on `/mnt/va_transfer_ro/Temp/EB`) and the SPC-in-RT literature.

---

## Problem

The clinical boards are not being adopted: "too much data to sort through." The saved
artifacts show the real cause is **state calibration, not presentation**:

| Surface (saved artifact) | Volume | Signal mix |
|---|---|---|
| Clinical dashboard `/spc/` | 5 linac rows | **5/5 linacs amber** — no dynamic range |
| Drift sentinels (Coast) | ~20 energies × 4 families | warn/action down every column |
| Weekly review `/spc/review/` | 12 rows | **1 actionable** (Coast 9MeV Dose Output ▲) + 11 chronic array sub-metrics (inflection points, leaf interstrip, AXB shift) |
| MPC board `/spc/mpc/` | **3,264 rows / 3,198 series** | **warn 1,548 (53%) · action 746 (25%) · ok 636 (22%)** |
| Unit board (Coast) | 1,233 rows | all "typical" |
| DQA CLI (user's own draft) | 8 series | focused, projection cones — the right instinct, wrong layer |

78% of MPC series in warn/action and 5/5 linacs amber mean the pages carry no triage
information. Also found: `review.html:65` renders literal `{{ coverage.series }}`
(variable inside `{% trans %}` — never interpolates; untested).

## Literature → prescriptions (the review the user asked for)

| Source | Prescription | What it fixes here |
|---|---|---|
| Pawlicki 2005 (Med Phys) + Western Electric/Nelson rules | States map to DECISIONS; warn = WE pattern (2σ point, 8-run, 6-trend), action = 3σ/spec fail — not raw 1σ crossings | MPC 53% warn collapses to the genuinely excursing few |
| Pawlicki onion (conformal/stability/predictive) | **Stable-but-out-of-band is a band/baseline problem, not an SPC event.** Chronic vs acute must split | The 11 chronic ambers leave the headline |
| Binny 2016/2021 (DQA3 constancy) | Control limits from a settled baseline; baselines need grace period + re-freeze on process shift | Coast (data from 2026-09-10, post-renumber) flags everything |
| El Mouden 2026 Radiography (QATrack+ dashboard, same LHD reading it) | Monthly governance = aggregates only: availability, completion, pass rates, sentinel trends | The missing Level-0 meeting page |
| Exception-based design / alert-fatigue PPV | Reviewers abandon systems below ~30% actionable; aim ≥ 50% | Review page PPV ≈ 8% today |
| **TG-142 clinical action levels (user addition)** | Drift is measured against the **clinical action limits set from TG-142 in myQA** (UTI tolerances act_low/tol_low/tol_high/act_high), not sigma multiples | Forecast crossings + sentinel "distance to action limit" become clinically meaningful: *"6FFF output 60% likely to cross its TG-142 action limit within 30 d"* |

## Design: the three-layer state model

```
Layer 1 CONFORMAL  : within the myQA/TG-142 band? (verdict red/amber — already built)
Layer 2 STABILITY  : WE/Nelson pattern vs own baseline → acute (new/trending) vs chronic (stable, out)
Layer 3 PREDICTIVE : P(cross the TG-142 action limit within 7/30 d) from the selected model
```

- **Acute**: new excursion or trending → headline surfaces.
- **Chronic**: stable and out → demoted to a *band-problem* queue (an engineering
  decision to recalibrate the band or accept the level — made once, calmly).
- **Forecast levels**: default from the series' UTI tolerance (TG-142 via myQA);
  sigma-multiple fallback only when no tolerance exists.
- **Sentinel tiers** (generalising the DQA CLI): `sentinel` (output/energy/flatness/
  symmetry aggregates per beam) vs `supporting` vs `diagnostic` (inflection points,
  leaf interstrip, AXB shifts). Only sentinels reach headline surfaces.

## Phases

### Phase 0 — Census (diagnostic, read-only) — DONE 2026-12-09
Output: `pdf/spc_triage_census.log` (prod, read-only via settings dance).

**Findings:**
1. **MPC warn flood decomposed**: warn 1,598 / action 765 / ok 674. Warns are
   **92% bare EWMA breaches** (1,285 + 200 with noise flag; Nelson only 111).
   **782 warn series have their latest RAW point within 1σ** — the converged
   EWMA limit at λ=0.2, L=2.7 is ±0.9σ, *tighter than one sigma*, so any
   persistent sub-σ offset warns forever. Action (765) is CUSUM/3σ-driven —
   a much healthier mix. → Confirms: warn state must be a WE-pattern +
   clinically-significant gate, not a raw EWMA-limit crossing.
2. **Clinical ambers are only 14 series** (not 60): 9 diagnostic-tier
   (inflection/leaf/interstrip), 4 myQA sentinels, 1 statistical sentinel
   (Coast 9MeV ▲ — the one true signal). Durations 1–4 sessions, none
   trending. The all-linacs-amber effect comes from "worst series per
   machine" OR-ing over diagnostic-tier rows. → Sentinel tiers fix the
   machine rows; review page PPV goes 1/12 → ~4/5.
3. **Reference/band mismatches — CORRECTED CENSUS (v2)**: the first
   comparison (raw value vs band) was wrong twice — QATrack tolerances are
   OFFSETS FROM THE UTI REFERENCE (`float_pass_fail` compares
   `diff = value − reference` against the band). Redone correctly:
   **45 of 1,353 banded series beyond action, 41 beyond tolerance** (6%).
   The samples show three genuine classes:
   - **Convention-mismatched references**: myQA-style ~100-centred Symmetry
     readings vs references near 0 (6MV Symmetry inline centre 100.75 vs
     ref 0.21 ±2 → permanent phantom action by QATrack math).
   - **Stale references**: Field Width 193.7 vs ref 49.8; Inflection Point
     −24.5 vs ref −99.9 (the DQA3 nominal moved, reference never refreshed).
   - **Decommissioned-unit junk**: LA414/LA512 outputs 21% off reference.
   → Phase 1a reframed: catalogue flag `centre_out_of_band` (diff-vs-
   reference predicate + myQA-passes condition); `fix_spc_bands` proposes
   REFERENCE (and band) corrections per class — reviewed dry-run; flagged
   series never feed forecast levels.

### Phase 1 — Engine state recalibration
- `monitor.py`/`recompute.py`: WE-pattern warn (2σ point, 8-run, 6-trend — reuse
  `nelson_rules`), action = 3σ/CUSUM/spec-fail (unchanged).
- Chronic/acute: new derived field on signal or series context (duration + trend +
  innovation stability); clinical service exposes `acute` flag.
- `forecast_levels` default from UTI tolerance action limits (TG-142), fallback
  sigma multiples; `scope.yaml` records the policy; `spc_amber_rate` re-measured
  after retuning (D3 contract).
- Re-backfill/recompute + full suite.

### Phase 2 — Tier curation
- `scope.yaml` families → sentinel/supporting/diagnostic; loaders + docs.
- Clinical table, sentinels, review page: sentinels only in headline; supporting on
  the machine page; diagnostic only at chart level.

### Phase 3 — Surfaces
- Homepage status strip (server-rendered from cached dashboard context; SPC section
  of `site_base`/homepage template): "LA524 output action (new) · Coast 9MeV ▲ · 3 quiet".
- Wall beam-status page `/spc/status/` — dark theme, one row per machine, sentinel
  sparklines + engine forecast cones, auto-refresh; the DQA CLI concept, fleet-wide.
- Monthly governance page `/spc/governance/` — El Mouden aggregates.
- Fixes: `review.html` blocktrans bug (+ test), homepage quick-link wording
  ("SPC review: control charts…" → clinical board naming).

## Risks
- State redefinition changes stored signal semantics → migration/backfill needed;
  nightly budget (D12) must absorb the recompute.
- TG-142 levels absent on some tests → explicit sigma-fallback + catalogue flag.
- Chronic demotion could hide real issues → chronic queue stays visible on machine
  page; counts shown on the strip.
- Amber-rule D3 record must be re-measured post-retuning (scope.yaml contract).

## Test strategy
- Unit: WE-pattern classifier (runs, trends, 2σ points), chronic/acute derivation,
  tolerance→forecast-level resolution incl. fallback, tier filters.
- Test-client: review page no longer lists chronic diagnostic-tier rows; homepage
  strip renders fleet line; wall page 200 + sentinel-only + dark layout; governance
  aggregates; `{{ coverage.series }}` now renders a number.
- Perf: wall page ≤ 1 s cold with 10 machines × sentinels (cached 10 min).
- Full suite + spc_amber_rate re-measurement + Playwright pass before deploy.
