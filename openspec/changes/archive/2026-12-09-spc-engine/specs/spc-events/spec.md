# spc-events

## Purpose

Record why process changes happen: automatically import machine-side events (MPC
re-baselines, software upgrades), infer candidate causes for unexplained steps, and
let a physicist confirm or reject each candidate with minimal effort, with defined
effects on segments, signals and forecasts.

## ADDED Requirements

### Requirement: Automatic event import from machine shares

The system SHALL scan the VA transfer shares for MPC `Check.xml` files and
`UpgradeBackup` archives and SHALL create events when a session's baseline reference
changes or an `IsBaseline` session exists (type mpc_rebaseline) and when an upgrade
backup appears (type software_upgrade). Scanning SHALL be incremental and SHALL NOT
modify the shares.

An imported re-baseline SHALL be scoped to the series of its template family at
its energy (Beam → beam series; Geometry → isocentre + gantry series, plus couch
series for EnhancedCouch variants; MLC/Collimation → collimation series including
individual-leaf series; couch → couch series), determined from the event's
`check_type`; a template the mapping does not recognise SHALL scope to all
MPC-family series of the unit (a safe superset) and SHALL NOT split non-MPC
series. Only events from imported sources MAY apply machine-wide (an empty
affected-series set means every series of the unit); an inferred or manually
entered event with no affected series SHALL apply to nothing.

#### Scenario: Re-baseline imported automatically
- **WHEN** consecutive MPC sessions for a machine's 6X beam check reference different baseline UUIDs
- **THEN** an mpc_rebaseline event is recorded for the machine on the date of the change, linked to the affected check templates and scoped to that template family's series

#### Scenario: Re-baseline of one family leaves other history intact
- **WHEN** a geometry-check re-baseline is imported for a machine
- **THEN** the machine's isocentre/gantry series gain the boundary at that date and its daily-constancy, chamber, CT and MRI series keep continuous history

### Requirement: Candidate inference for unexplained steps

When the detection engine finds a step change not explained by a known event, the
system SHALL create a candidate event for the affected series and date, annotated
with coincidences found within two days: monthly QA sessions, Down Day list entries,
and test list-instance comments. Candidates SHALL be ranked so likely calibrations
surface first.

#### Scenario: Step near a monthly QA session is annotated
- **WHEN** a step is detected in 6X output one day after the machine's monthly dosimetry session
- **THEN** the candidate event lists that session as a coincidence and the weekly review presents it as a likely calibration

### Requirement: One-click confirmation

From the weekly review, the series chart, or a notification deep link, a physicist
SHALL be able to confirm a candidate as an external calibration in a single
pre-filled dialog: date (pre-filled), machine (fixed), affected series (pre-ticked to
those that stepped), suggested adjustment magnitude (pre-filled from the step),
optional note. Confirming SHALL: close the ticked series' segments at the event date,
reset their EWMA/CUSUM and run-rule state, store the adjustment amount, resolve the
associated alarms, and record a linked service event with the confirming user and
time. A confirm with no series ticked SHALL be refused: for an inferred or manual
candidate that would otherwise apply to nothing.

#### Scenario: Confirming explains only the ticked series
- **WHEN** a physicist confirms a calibration for a date on which 6X output and 6X uniformity both stepped, but ticks only output
- **THEN** the output series gains a segment boundary and cleared signal state, the adjustment amount is recorded, a linked service event exists, and uniformity remains an unexplained candidate

#### Scenario: Confirming with no series ticked is refused
- **WHEN** a physicist submits the confirm dialog with every series unticked
- **THEN** the candidate stays open, no boundary is applied, and the dialog explains that at least one series must be ticked

### Requirement: Alternative labels and their effects

A candidate MAY instead be labelled planned_service, component_replaced,
epid_calibration, data_error, or left as unknown. Only candidate events MAY be
relabelled — a confirmed event's applied effects are locked against silent
retyping. Non-data-error labels SHALL close
segments like a calibration. The data_error label SHALL exclude the affected
instances from baselines, signals and forecasts without creating a segment boundary
(their cleaned values SHALL NOT feed any statistic, and undo SHALL restore them).
Unknown candidates SHALL persist and remain visible in the weekly review until
resolved, escalating when unexplained beyond two weeks.

#### Scenario: Data error removes points without splitting history
- **WHEN** a step is labelled data_error for the instances around it
- **THEN** those instances are excluded from all statistics, no segment boundary is created, and the step no longer appears unexplained

### Requirement: Manual and retroactive entry

A physicist SHALL be able to add an event directly with an arbitrary past date (e.g.
an output adjustment remembered from a service report). Affected series SHALL be
recomputed as if the event had always existed.

#### Scenario: Retroactive calibration entered
- **WHEN** a calibration is entered manually for a date two months in the past
- **THEN** the affected series' segments, baselines, signals and forecasts are recomputed with the boundary at that date

### Requirement: Undo

A confirmed or manually entered event SHALL be undoable by a physicist. Undoing
SHALL restore the previous segment structure for the affected series, void (not
delete) the linked service event so the audit trail is preserved, record WHO undid
the event and when, and recompute the
affected statistics.

#### Scenario: Undo restores continuity
- **WHEN** a mistakenly confirmed calibration is undone
- **THEN** the affected series no longer has a boundary at that date, the linked service event is voided, and baselines and forecasts match their pre-confirmation recomputation
