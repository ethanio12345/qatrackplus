# Design — spc-triage-recalibration

Decisions from the explore session + Phase 0 census (`pdf/spc_triage_census.log`).

### D1 — Warn is a pattern, not a limit

The EWMA limit at λ=0.2, L=2.7 converges to ±0.9σ — tighter than one sigma —
so a bare `ewma_breach` warns any series with a persistent sub-σ offset (782
series had latest raw |z|≤1 while warn). The display-status gate becomes:
action = `beyond_limits` (3σ) ∪ `cusum_breach` (unchanged); warn = Nelson
pattern only (runs/trends/2σ points — `nelson_rules` already computes these).
EWMA breach stays persisted, drawn as the EWMA band on charts, and feeds
forecasting. Re-check: warn count 1,598 → ~110–250 expected; re-measure the
D3 amber rule after retuning (scope.yaml contract).

### D2 — Acute/chronic is derived, not stored

No new model field: at assembly time a series with warn/action status is
ACUTE if (status within last 3 sessions) OR (forecast state amber/red =
trending); otherwise CHRONIC. Chronic ambers demote: machine-level rows take
their state from sentinel-tier ACUTE series only; chronic queue counts render
on the strip and machine page. Rationale: keeps signals immutable records;
classification policy can evolve without migrations.

### D3 — Forecast levels from validated clinical bands

`forecast_levels` default resolution order: (1) validated QATrack+ tolerance
on the unit/test (percent-type converted at the current level: raw = level ×
(1 + pct/100); absolute used as-is), act limits → action level, tol limits →
early-warning level; (2) sigma multiples fallback when absent or
integrity-flagged. Provenance (`tolerance` | `sigma_fallback`) stored on the
forecast row's selection dict. The existing "tolerance may override" wording
inverts: tolerance is the default, sigma is the fallback.

### D4 — Offset-band detection predicate

A series is an offset-band candidate when: segment centre outside
[act_low, act_high] (percent bands converted) AND the last 3 stored myQA
verdicts pass. Both conditions together distinguish import-offset classes
(Jaw 100.5 vs ±1) from genuine violations (which would carry failing
verdicts). Correction proposes offsetting the band to the centre while
preserving width, cross-checked against ≥2 peers of the same family with
similar readings; dry-run default.

### D5 — Tiers are declarative regexes in scope.yaml

`review_tiers:` per area: `sentinel:` / `diagnostic:` family-name patterns
(census regexes: inflection|interstrip|leaf|axb|shift|profile → diagnostic;
output|energy|flatness|symmetry|center|dose|uniformity|constancy →
sentinel); everything else supporting; unknown → supporting (spec scenario).
Loader in scope.py cached alongside lanes. Gate points: machine-level worst
state (sentinel only), review headline (sentinel + supporting acute),
drift-sentinel matrix (sentinel only), diagnostic rows on machine page only.

### D6 — Surfaces ride existing caches

Homepage strip server-renders from the cached dashboard context (same
10-min/`?fresh=1` cache; no second computation). Wall page: new cached
context per machine-set (sentinel series only → ~200 series), sparklines as
inline PNG data URIs from the existing charting module with the
data-version cache keys; dark CSS; `<meta refresh>` 5 min. Governance page:
aggregates via one query per block (completion from test-list instances,
pass rates from test instances, service events from the service-log models),
cached 1 h.

### D7 — Band correction never touches myQA

`fix_spc_bands` writes QATrack+ Tolerance rows only (the myQA side stays
read-only per project convention); the 03:37 import refreshes UTI links.
Corrections are per-tolerance records with before/after in the log to `pdf/`.
