# spc-reporting

## Purpose

Surface the engine's outputs to the department: a weekly physics review with
effortless event confirmation, a monthly trend-report SPC section, red/amber
notifications, and cross-machine deviation benchmarking for mean-centred geometric
metrics.

## ADDED Requirements

### Requirement: Weekly physics review

The system SHALL provide a weekly review view showing, per machine: red and amber
series; unexplained step candidates ranked with their coincidences; noise-changed
signals; and filtered-value summaries. The candidate confirmation SHALL be a single
pre-filled dialog reachable from the row. Access SHALL be restricted to authorised
reviewer groups (configurable; default Physicist plus Admin).

#### Scenario: Physicist confirms from the review in one interaction
- **WHEN** a physicist opens the weekly review and activates confirm on the top candidate
- **THEN** a pre-filled dialog opens with date, machine, affected series ticked and suggested magnitude, and one submission records the event with its full effects

#### Scenario: Non-reviewer cannot access the review
- **WHEN** a user without membership of the authorised reviewer groups opens the review URL
- **THEN** access is denied

### Requirement: Red/amber notifications

The system SHALL email configured groups a summary of red and amber series with deep
links that open the corresponding series chart or confirmation dialog. Emails SHALL
only be sent when alerts are enabled (shadow mode off).

#### Scenario: Red state notifies with a deep link
- **WHEN** a series enters red while alerts are enabled
- **THEN** a notification email to the configured group includes that series and a link that opens its confirmation/chart view

#### Scenario: Shadow mode suppresses email
- **WHEN** a series enters red while the system is in shadow mode
- **THEN** the state is visible in the review but no email is sent

### Requirement: Monthly trend-report SPC section

The monthly trend report pack SHALL include an SPC section per machine: control
charts with event annotations, current baselines, forecast summaries with crossing
tables, the period's event/adjustment ledger, and the period's red/amber states.
Rendering SHALL reuse the existing trend-report pipeline (scheduling, detached spawn,
zip packaging, mirror copy) and SHALL NOT alter previously generated reports.
Non-linac series (CT, MRI, chambers, DXR) are surfaced through the weekly review and
per-series chart views.

#### Scenario: Monthly section renders with events
- **WHEN** the monthly trend report runs for a machine with a confirmed calibration and an amber series in the window
- **THEN** the pack shows the series chart with the calibration marked, the crossing table, the ledger entry with its adjustment amount, and the amber status; previously generated packs are unchanged

### Requirement: Series chart view

Each tracked series SHALL have a chart view showing measured values, segment
boundaries, baselines and limits, event markers, forecast band and crossing table,
with an "explain this step" action beside any unexplained step.

#### Scenario: Unexplained step offers explanation in place
- **WHEN** a physicist views a series chart containing an unexplained step
- **THEN** an explain action beside that step opens the same pre-filled confirmation dialog as the weekly review

### Requirement: Fleet deviation benchmarking

For mean-centred geometric metrics (isocentre size and offsets, gantry, collimator,
jaw, couch, MLC offset metrics) the system SHALL compute each machine's current
segment centre as a robust deviation from the fleet of comparable machines in units
of between-machine dispersion, and present it as a heatmap. Baseline-relative
dosimetric metrics (output, uniformity, centre shift) SHALL be excluded from fleet
comparison.

#### Scenario: Outlying machine highlighted
- **WHEN** one machine's isocentre size centre sits several fleet-dispersion units from the fleet median while peers cluster together
- **THEN** the heatmap highlights that machine/metric cell and its value

#### Scenario: Drifting metric excluded from fleet view
- **WHEN** the fleet view is rendered
- **THEN** MPC output, uniformity and centre-shift metrics do not appear in it
