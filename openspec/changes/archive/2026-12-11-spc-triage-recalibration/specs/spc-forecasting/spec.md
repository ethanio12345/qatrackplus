# spc-forecasting

## Purpose

Ties the forecast-crossing levels to the CLINICAL action levels: the trend alert
becomes "drifting toward the TG-142-derived action limit we set in myQA", not an
abstract sigma multiple. Requires valid bands (the spc-triage-recalibration band
integrity audit) before they feed levels.

## MODIFIED Requirements

### Requirement: Crossing-time distributions

The system SHALL produce, for the tolerance levels configured on the series, a
crossing-time distribution via simulation of the selected model, reporting per
level: probability of crossing within 7 days, within 30 days, the median crossing
date, and the earliest plausible (5th percentile) date.

The crossing levels SHALL default to the series' clinical action levels: the
action level from the QATrack+ tolerance attached to the unit/test (the myQA
import of the TG-142-derived band), and the early-warning level from the same
band's tolerance limits — converting percent-type bands to reading units at the
current level. Sigma-multiple defaults SHALL be used only when the series has no
attached tolerance or the band fails integrity validation (degenerate,
zero-width, or flagged offset-band). The level provenance SHALL be recorded on
the stored forecast row (tolerance-derived or sigma-fallback).

#### Scenario: Drifting output yields an ordered crossing table
- **WHEN** forecasts are computed for a 6X output series with a TG-142-derived ±2 % band currently at +1.0 % with an upward drift
- **THEN** the tolerance-derived action level (102) replaces the sigma default and the crossing table reports P(7 d), P(30 d), median and earliest dates against it

#### Scenario: Invalid band falls back honestly
- **WHEN** a series' attached tolerance is flagged offset-band or degenerate
- **THEN** the forecast uses the sigma-multiple default, the stored row records the fallback provenance, and the band-problem queue lists the series

### Requirement: Red and amber alert states

For each forecastable series the system SHALL use a clinical action level and
early-warning level resolved as above (tolerance-derived when valid, sigma
fallback otherwise). The system SHALL set red when the probability of crossing
the action level within 7 days is at least 0.5, or when two consecutive points
lie beyond the action level. It SHALL set amber when the probability of crossing
the action level within 30 days is at least 0.5, or the probability of crossing
the early-warning level within 7 days is at least 0.5, or a directional
EWMA/CUSUM signal is active toward the action level.

#### Scenario: Imminent crossing raises red
- **WHEN** the fitted model gives a 60 % probability of crossing the TG-142 action level within 7 days
- **THEN** the series is in red state

#### Scenario: Nearer-term concern raises amber only
- **WHEN** the probability of crossing within 7 days is 10 % but within 30 days is 70 %
- **THEN** the series is in amber state and not red
