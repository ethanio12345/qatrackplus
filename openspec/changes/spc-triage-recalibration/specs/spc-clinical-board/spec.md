# spc-clinical-board

## Purpose

Adds band integrity (the offset-band class) to the tolerance catalogue and
reworks headline composition: review PPV, homepage status strip, the dark
beam-status wall page, and the monthly governance page.

## ADDED Requirements

### Requirement: Band integrity audit and correction

The tolerance catalogue SHALL flag `centre_out_of_band`: a series whose open
segment centre, taken as a difference from the unit/test reference (percent
bands converted at the reference), lies beyond its action band while recent
stored myQA verdicts pass — distinguishing stale or convention-mismatched
references (a symmetry series centred near 100 against a reference near 0)
from genuine violations. A `fix_spc_bands` command SHALL list candidates
with reference, band, centre and the peer cross-check, propose corrections
(reference and/or band), and SHALL be dry-run by default — QATrack+
tolerances and references are written only on explicit `--apply`.
Flagged series SHALL never feed forecast-crossing levels.

#### Scenario: Stale reference is detected and proposed
- **WHEN** a symmetry series' centre sits near 100 against a reference near 0 with a ±2 band, while myQA verdicts pass
- **THEN** the dry-run proposes a reference correction to the metric's nominal with the peer cross-check shown

#### Scenario: Apply requires explicit review
- **WHEN** the physics review accepts the proposed corrections
- **THEN** `--apply` writes only the accepted corrections and the catalogue flags clear on the next build

### Requirement: Fleet status strip

The application home page SHALL render a permission-gated SPC status strip
above the task trees: one line for the fleet — machines quiet count, acute
clinical flags with machine names, active trend alerts, and overdue
assessments — served from the same cached dashboard context as the clinical
board, linking to the boards. Physicists get the Level-1 glance without
changing their existing habit.

#### Scenario: Quiet fleet reads quiet
- **WHEN** no sentinel series is amber, action, or trending
- **THEN** the strip reads "All quiet" with the machine count and no per-machine items

#### Scenario: One new action is the headline
- **WHEN** a sentinel output goes action overnight
- **THEN** the strip names that machine and series first, linking to its chart

### Requirement: Beam status wall page

A dark-theme, always-on page at the SPC prefix SHALL render one row per
machine: sentinel-tier metrics with sparkline + engine forecast cone, state
dots from the engine vocabulary, as-of dates and staleness, auto-refreshing.
It SHALL render within one second from the surface cache with sentinel series
only, and SHALL use the MPC/engine vocabulary — never clinical red/amber
wording.

#### Scenario: Wall page renders the sentinel set fast
- **WHEN** the section monitor loads the wall page for ten machines
- **THEN** each machine's sentinel sparklines, cones and states render in under one second from the cached context

### Requirement: Monthly governance review

A governance page SHALL aggregate the month for the physics meeting: QA
completion rates per list, pass rates, unreviewed session counts, service
events, sentinel trend counts, and the band-problem queue size — aggregates
only, no per-point time series.

#### Scenario: Monthly meeting loads one page
- **WHEN** the monthly physics review opens the governance page
- **THEN** completion, pass rates, service events and queue sizes for the trailing month render as aggregates with per-machine breakdown
