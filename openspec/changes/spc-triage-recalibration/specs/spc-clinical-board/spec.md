# spc-clinical-board

## Purpose

Adds band integrity (the offset-band class) to the tolerance catalogue and
reworks headline composition: review PPV, homepage status strip, the dark
beam-status wall page, and the monthly governance page.

## ADDED Requirements

### Requirement: Band integrity audit and correction

The tolerance catalogue SHALL flag offset-band mismatches: a series whose
segment centre lies beyond its action band while recent stored myQA verdicts
pass indicates a myQA delta band imported without the reading offset (or a
unit mismatch). A `fix_spc_bands` command SHALL detect candidates, propose
offset-corrected bands preserving width, cross-check against peer series of
the same family, and SHALL be dry-run by default — QATrack+ tolerances are
written only on explicit `--apply`. Offset-band-flagged series SHALL never
feed forecast-crossing levels.

#### Scenario: Offset band is detected and proposed
- **WHEN** a jaw-position series reads 100.5 against a zero-centred ±1 absolute band while myQA verdicts pass
- **THEN** the dry-run proposes a band offset to the reading scale (99.5–101.5 preserving width) with the peer cross-check shown

#### Scenario: Apply requires explicit review
- **WHEN** the physics review accepts the proposed bands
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
