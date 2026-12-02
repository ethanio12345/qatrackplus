# spc-detection

## Purpose

Turn cleaned series into per-segment statistical baselines and ongoing control
signals that distinguish normal process noise from shifts, drifts and noise changes.

## ADDED Requirements

### Requirement: Segment-structured history

Each series SHALL be divided into ordered segments separated by known events
(confirmed calibrations, MPC re-baselines, service/component/software/EPID events,
manual markers) and by detected change points. Baselines and Phase II monitoring
SHALL be computed within segments only, never across segment boundaries. A segment
whose first point starts at a known event boundary SHALL record that provenance
(a source of "event" and a reference to the event); undoing (voiding) an event
SHALL release the segment boundary it created so the surrounding history merges
again.

#### Scenario: Calibration splits the baseline
- **WHEN** an external calibration on a machine's 6X output is confirmed for date D
- **THEN** the 6X output series has a segment boundary at D referencing the event, and the centre estimated after D reflects only post-D data

#### Scenario: Undo merges the segments back
- **WHEN** a confirmed event that created a segment boundary is undone
- **THEN** the boundary is released, the surrounding segments merge, and the series no longer references a segment sourced to that event

### Requirement: Tier-aware Phase I baseline estimation

For each segment the system SHALL estimate a centre (the segment median) and a
sigma defined as the standard deviation of the segment's first settling-window
clean points, and expose control limits at three sigma, with
minimum clean-point counts scaled to the cadence tier (daily 10, weekly 6, monthly 5,
quarterly 4) before full limits apply. Segments below the tier floor that have no
predecessor SHALL be reported as insufficient rather than given limits. The sigma
basis SHALL absorb the within-era (autocorrelated) spread of the data: short-term
individuals/moving-range scaling SHALL NOT be used for limits, because it
underestimates the spread of autocorrelated QA series and floods the chart with
false actions.

#### Scenario: Baseline appears once enough data accrues
- **WHEN** a new daily-cadence segment accumulates its tenth clean point
- **THEN** the segment shows a centre, segment sigma, and three-sigma control limits, and the insufficient marker is gone

#### Scenario: Autocorrelated series keeps a usable action rate
- **WHEN** a strongly autocorrelated daily series (lag-1 correlation ≈ 0.5–0.6) is monitored against its settle-window sigma
- **THEN** the fraction of settled points beyond the three-sigma limits stays in the low single digits rather than the double-digit rate a short-term moving-range basis produces

### Requirement: Provisional baseline after events

At a segment boundary the system SHALL resume monitoring on the first post-boundary
point using a provisional baseline: the previous segment's sigma and a
provisional centre (the last clean pre-boundary value). The centre SHALL be
re-estimated from post-boundary data after a tier-specific number of clean points
(daily 5, weekly 3, monthly 3, quarterly 2), with full Phase I re-baselining at the
tier floor. Monitoring SHALL NOT be suspended between an event and full Phase I
re-baselining, and points evaluated against a provisional baseline SHALL be marked
as such.

#### Scenario: Monitoring continues immediately after a calibration
- **WHEN** a calibration is confirmed and the next daily point arrives
- **THEN** the point is evaluated against a provisional baseline (inherited sigma), flagged as provisional, without a monitoring blackout

#### Scenario: Provisional centre settles
- **WHEN** the tier-specific number of clean post-calibration points has accrued
- **THEN** the provisional centre is replaced by an estimate from post-calibration data, and the provisional marker clears once the tier floor is reached

### Requirement: Phase II monitoring rules

Every new point SHALL be evaluated against the current segment's baseline using:
breach of the three-sigma limits, EWMA, two-sided CUSUM, and Nelson run rules. Each
rule outcome SHALL be persisted per point with a status of ok, warn or action.

#### Scenario: Point beyond limits is flagged
- **WHEN** a new value lies outside the segment's three-sigma control limits
- **THEN** the point is stored with status action and appears on the series chart as an action point

#### Scenario: Small sustained drift is caught by time-weighted rules
- **WHEN** successive values sit consistently on one side of the centre but within the three-sigma limits
- **THEN** the EWMA and/or CUSUM rule marks the affected points warn even though no single point breaches a limit

### Requirement: Noise-change detection

When a new segment's sigma differs from the previous segment's by more
than 50 %, the system SHALL raise a "process noise changed" signal for that series,
distinct from centre-shift signals. Because change-point search cannot split a
pure-variance regime (no mean step), the open segment SHALL additionally be checked
against its frozen baseline: when the recent-window sigma at the segment tail
differs from the frozen baseline sigma by more than 50 %, the system SHALL raise
the same noise-changed signal at the segment's last point.

#### Scenario: Variability increase after service
- **WHEN** the segment following a component replacement has roughly double the previous segment's sigma
- **THEN** the series carries a noise-changed signal and the weekly review surfaces it

#### Scenario: Subtle variance-only drift inside a stable segment
- **WHEN** a segment whose baseline is frozen keeps its centre but its recent scatter quietly widens by more than 50 % against the frozen sigma
- **THEN** the segment's last point carries a noise-changed signal even though no boundary was detected

### Requirement: Idempotent recomputation

Recomputing a series (backfill or correction) SHALL produce the same baselines,
segments and signals as incremental evaluation of the same data, and SHALL NOT
duplicate or orphan stored signals.

#### Scenario: Backfill matches incremental
- **WHEN** the full history of a series is recomputed from scratch after corrections
- **THEN** segment boundaries, baselines and per-point statuses match the previously stored values for unchanged data
