# spc-forecasting

## Purpose

Forecast drift in constancy series so the department knows, with stated uncertainty,
when a series is expected to cross its tolerance levels, and raise red/amber alerts
accordingly.

## Requirements

### Requirement: Ensemble fitting within segments

For each forecastable series the system SHALL fit, within the current segment only,
a set of methods comprising at least: autoregressive moving-average models in both
stationary and differenced-with-drift forms, a damped-trend exponential smoothing
model, and a robust segment slope. Including a stationary form SHALL keep forecast
intervals for stable series bounded over the horizon rather than widening
indefinitely. Method choice or weighting SHALL be determined by rolling-origin
backtesting at short (~5 working day) and medium (~20 working day) horizons, scored
on forecast error and prediction-interval quality, and the selection SHALL be
persisted per series, refreshed weekly and after any segment change.

#### Scenario: Drifting series favours a trend-capable method
- **WHEN** backtesting runs on a series whose segment shows a steady upward drift
- **THEN** the persisted selection prefers a trend-capable method over a flat persistence forecast, based on lower backtest error at both horizons

#### Scenario: Stable series keeps bounded intervals
- **WHEN** backtesting runs on a series that oscillates around a stable segment centre
- **THEN** the selection does not prefer a differenced model whose intervals widen without bound over the horizon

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

### Requirement: Forecast reset on events and insufficient data

After a segment boundary (confirmed event, re-baseline, change point) forecasts SHALL
use only post-boundary data. Until the segment has enough points, the forecast state
SHALL read "insufficient data since <date>" and SHALL NOT extrapolate across the
boundary.

#### Scenario: No extrapolation across a calibration
- **WHEN** a calibration is confirmed three days ago and only two post-calibration points exist
- **THEN** the forecast shows insufficient data since the calibration date and no crossing dates are produced

### Requirement: Honest absence of drift

When the fitted trend is not distinguishable from zero and simulated crossing
probability within the reporting horizon is below 5 %, the system SHALL report that
no crossing is forecast rather than presenting a spurious date. Series that are not
configured as forecastable SHALL report "not forecast" rather than an empty or
spurious forecast.

#### Scenario: Stationary series reports no forecast
- **WHEN** a forecastable series oscillates around a stable centre with its configured levels far away
- **THEN** its forecast state reads no crossing forecast within the horizon and no red/amber state is set

#### Scenario: Non-forecastable series says so
- **WHEN** a geometry or individual-leaf series is viewed
- **THEN** its forecast state reads not forecast and no crossing dates are produced
