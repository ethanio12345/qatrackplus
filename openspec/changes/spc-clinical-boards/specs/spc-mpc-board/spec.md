# spc-mpc-board

## Purpose

Give Varian MPC daily QA its own surface with the full SPC capability — per-energy
beam checks, forecasts, MLC leaf detail — while keeping its vendor machine thresholds
visually and verbally distinct from clinical action limits, so MPC trending is never
read as clinical red.

## ADDED Requirements

### Requirement: MPC beam-check board

The MPC board SHALL present the MPC beam-check scope (output change, uniformity
change, centre shift, geometry, collimation, couch) grouped by machine and energy,
with the engine's full capability: segment state, series charts with events and
forecast bands, trend alerts, and the fleet view where eligible. Varian MPC
thresholds SHALL be drawn on charts as reference lines labelled as machine thresholds.
The board SHALL NOT use the clinical red/amber vocabulary; its states SHALL be the
engine's statistical states and trend alerts.

#### Scenario: Machine threshold is labelled, not clinical

- **WHEN** a chart on the MPC board shows a Varian threshold line
- **THEN** the line is labelled as a machine threshold and the board never describes a
  crossing of it as a clinical action-limit breach

#### Scenario: Full engine capability is reachable

- **WHEN** a physicist opens an MPC beam-check series from the board
- **THEN** the series chart shows segments, confirmed events, the forecast band and its
  trend-alert state as on any other series

### Requirement: MLC leaf bank view

MLC leaf series SHALL be presented as a bank-by-leaf heat map per machine and energy
rather than as a flat list of individual series, with a drill-down from any leaf to
its full series chart. The heat map SHALL summarise the leaf-level residuals so a
single problem leaf is findable among the per-leaf series.

#### Scenario: A problem leaf is findable

- **WHEN** one leaf's residuals stand out from its bank
- **THEN** the heat map shows that leaf distinctly and drill-down opens its series chart

#### Scenario: Leaf series never render as a flat list

- **WHEN** a machine has per-leaf MLC series
- **THEN** the MPC board presents them through the bank view, not as hundreds of table rows

### Requirement: Trend alerts replace forecast red/amber wording

Wherever a forecast state is displayed, the wording SHALL be "trend alert" with its
level (for example high or medium) rather than red/amber, so the word red on any SPC
surface refers only to a clinical action-limit breach. Stored forecast states and
alert e-mails SHALL use the same wording.

#### Scenario: Forecast state displays as a trend alert

- **WHEN** a series' forecast state is the level currently displayed as amber
- **THEN** the surface shows "trend alert (medium)" rather than the word amber

#### Scenario: Digest wording matches the surfaces

- **WHEN** the nightly forecast digest is composed
- **THEN** it describes series by trend-alert level and never by clinical red/amber
