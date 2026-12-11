# spc-detection

## Purpose

Recalibrates the display state semantics: a warn is a Western Electric / Nelson
PATTERN (run, trend, or 2-sigma point), not a bare EWMA limit crossing — the
Phase 0 census showed the converged EWMA limit (±0.9σ) classified 53% of MPC
series as warn, destroying triage value. Also derives an acute/chronic
classification so stable-but-out-of-band series are a band problem, not an alarm.

## MODIFIED Requirements

### Requirement: Phase II monitoring rules

Every new point SHALL be evaluated against the current segment's baseline using:
breach of the three-sigma limits, EWMA, two-sided CUSUM, and Nelson run rules. Each
rule outcome SHALL be persisted per point with a status of ok, warn or action.

The stored status SHALL follow the published decision rules: action SHALL be
assigned when the three-sigma limits are breached or the two-sided CUSUM crosses
its decision interval; warn SHALL be assigned only for a Western Electric /
Nelson PATTERN — a point beyond two sigma, a run of at least eight consecutive
points on one side of the centre, or a sustained trend — and a bare EWMA limit
breach SHALL NOT by itself produce a warn. The EWMA outcome SHALL continue to be
persisted per point and drawn on the series chart, and SHALL feed the forecasting
layer, but no longer gates the display status.

The system SHALL additionally classify each series with a current warn or action
status as ACUTE (the status is new — within the last three sessions — or the
series carries a trending forecast state) or CHRONIC (stable level, flat trend,
sustained duration). Headline surfaces SHALL present acute series; chronic
series SHALL remain visible on machine-level drill-down as a band-problem queue
with counts shown on summary surfaces.

#### Scenario: Point beyond limits is flagged
- **WHEN** a new value lies outside the segment's three-sigma control limits
- **THEN** the point is stored with status action and appears on the series chart as an action point

#### Scenario: Sustained shift is caught by time-weighted rules
- **WHEN** successive values sit consistently on one side of the centre and the CUSUM crosses its decision interval
- **THEN** the affected points are stored with status action

#### Scenario: Small sustained drift is caught by time-weighted rules
- **WHEN** successive values sit consistently on one side of the centre but within the three-sigma limits
- **THEN** the CUSUM rule marks the affected points action when its decision interval is crossed, and the EWMA statistic and band remain visible on the series chart as analytics

#### Scenario: Bare EWMA breach alone no longer warns
- **WHEN** the EWMA statistic crosses its converged limit while the latest raw point lies within one sigma of the centre and no Nelson pattern is present
- **THEN** the point is stored with status ok, the EWMA breach remains visible on the series chart, and the series is not presented as warn on any board

#### Scenario: Eight-point run warns
- **WHEN** eight consecutive clean points lie on the same side of the centre within the three-sigma limits
- **THEN** the latest point of the run is stored with status warn

#### Scenario: Chronic amber is demoted from the headline
- **WHEN** a series has been amber for more than the acute window with a flat trend and stable innovation
- **THEN** the clinical boards classify it chronic, machine-level rows do not adopt its state, and the weekly review lists it in the band-problem queue rather than the headline
