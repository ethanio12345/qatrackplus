# Proposal: spc-triage-recalibration

## Why

The clinical boards are not being adopted ("too much data to sort through"). The
Phase 0 census (`pdf/spc_triage_census.log`, 2026-12-09) shows the cause is state
calibration, not presentation:

- **MPC lane**: warn 1,598 / action 765 / ok 674 — 92% of warns are bare
  EWMA-limit breaches, and the converged EWMA limit (±0.9σ) is tighter than one
  sigma, so persistent sub-σ offsets warn forever. 782 warn series have their
  latest raw point within 1σ.
- **Clinical lane**: only 14 amber series exist; 9 are diagnostic-tier array
  sub-metrics (inflection points, leaf interstrip) that make all 5 linacs show
  machine-level amber via "worst series per machine".
- **Band integrity**: 550 of 1,352 banded clinical series have segment centres
  beyond their action bands — myQA delta bands imported as zero-centred
  absolutes (Jaw position 100.5 vs ±1; outputs ~100.8 vs ±2) plus unit
  mismatches on diagnostic metrics. This blocks measuring drift against the
  TG-142-derived clinical action levels.

## What changes

1. **Band integrity first**: `fix_spc_bands` (dry-run default) detects
   centre-outside-band-while-myQA-passes series, proposes offset-corrected
   bands; catalogue gains an `offset-band` flag; only valid bands feed
   forecast levels.
2. **State recalibration**: warn = Western Electric/Nelson pattern (runs,
   trends, 2σ points) — a bare EWMA breach no longer warns; action unchanged
   (3σ/CUSUM/spec-fail). Chronic (stable, out-of-band, flat) split from acute
   (new/trending); chronic demoted from headline surfaces.
3. **Forecast levels from clinical action levels**: the series' TG-142-derived
   myQA band (converted, validated) is the default forecast-crossing level —
   trend alerts mean "drifting toward the clinical action limit".
4. **Sentinel tiers**: metric families classified sentinel / supporting /
   diagnostic in `scope.yaml`; only sentinels drive machine-level state and
   headline surfaces.
5. **Surfaces**: homepage status strip (rides the existing habit), dark
   always-on beam-status page `/spc/status/`, monthly governance page
   `/spc/governance/` (El Mouden aggregates); fixes the review.html
   blocktrans bug and homepage quick-link wording.

## Scope / non-goals

- No changes to ingestion, segmentation, or model selection.
- No new state stored per point: signal statuses at recompute time change
  (warn rule), plus a derived acute/chronic classification computed at
  assembly time from existing fields.
- Band corrections land only via the reviewed dry-run list; the command never
  silently rewrites tolerances.

## Risks

- Stored signal statuses change semantics → recompute + re-backfill needed;
  nightly budget must absorb it (spc_amber_rate re-measured after, D3).
- Chronic demotion could hide genuine issues → the band-problem queue stays
  visible on machine pages and counts on the strip.
- Band correction touches clinical verdict semantics → dry-run list reviewed
  by physics before any --apply.

## Test strategy

Unit tests for the WE-pattern warn gate, chronic/acute derivation, band-offset
detection + correction math, tier filters, and tolerance→forecast-level
conversion (percent/absolute). Test-client tests for the surfaces, review
page composition, homepage strip, wall page perf (≤ 1 s cached-cold),
governance aggregates, and the coverage-variable fix. Full suite +
`spc_amber_rate` re-measurement + Playwright pass before deploy.
