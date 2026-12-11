# spc-clinical-board

## Purpose

Present the clinical QA surface (daily constancy, monthly linac, chamber, CT, MRI and
ExacTrac scopes) under the MPPG 8.b vocabulary, where red means the myQA action limit,
amber means the tolerance/warning range, and the state shown is the latest measurement —
so a physicist can query any series' history and answer "what is the beam running at
today" without mistaking statistical drift for a clinical breach, and without MPC
personal-trending data on the clinical pages.

## Requirements

### Requirement: Clinical lane separation

The pages at the SPC clinical prefix SHALL list only clinical-scope series (the
daily-constancy, monthly-linac, chamber, CT, MRI and ExacTrac scope areas) and SHALL
NOT list MPC series (beam checks or MLC leaf checks). MPC series SHALL appear only on
the MPC board. The separation SHALL be presentation only: ingestion, detection and
storage are unchanged, and every series remains reachable through lookup.

#### Scenario: MPC series absent from the clinical board

- **WHEN** a physicist opens the clinical dashboard or any clinical class table
- **THEN** no MPC beam-check or MLC leaf series appears in any table or matrix cell

#### Scenario: Clinical series absent from the MPC board

- **WHEN** a physicist opens the MPC board
- **THEN** only MPC-area series are listed

#### Scenario: Separation is reversible without data changes

- **WHEN** the lane configuration is changed
- **THEN** series appear on the other lane without any re-ingestion or registry change

### Requirement: Clinical status vocabulary

Each series SHALL display a clinical state with these meanings: red — beyond the myQA
action limit; amber — outside tolerance but within the action limit (the MPPG 8.b
"warning range"); green — within tolerance. For monthly-tier series the amber/red
source SHALL be the latest instance's imported myQA verdict. For series whose myQA
source has no warning tier (single-band daily constancy), amber SHALL come from the
statistical normal range and SHALL be labelled as statistical wherever it is shown.
Trend information (SPC signals, forecast state) SHALL be displayed as a separate glyph
or label and SHALL never be the colour that communicates the clinical state. A series
whose tolerance band is degenerate (zero width) or whose latest reading is not
applicable SHALL show not-applicable rather than a computed breach.

#### Scenario: Monthly breach shows red from the myQA verdict

- **WHEN** the latest imported instance of a monthly series has verdict action
- **THEN** the series shows red with the breach date

#### Scenario: Daily statistical amber is labelled

- **WHEN** a daily-constancy series' latest point is outside its statistical normal
  range but within the myQA single band
- **THEN** the series shows amber with a statistical label, not red

#### Scenario: Trend is never the clinical colour

- **WHEN** a series carries SPC signals or a forecast state but its latest clinical
  verdict is within tolerance
- **THEN** the series shows green (or amber per its verdict) plus a separate trend
  glyph, and never red from trend alone

#### Scenario: Degenerate band shows not applicable

- **WHEN** a series' tolerance band has zero width (for example an inapplicable-energy
  link) or its latest reading is recorded as not applicable
- **THEN** the board shows not-applicable instead of computing a breach from the numbers

### Requirement: Status reflects the latest instance

The displayed clinical state SHALL be derived from the series' latest instance or
point. Earlier flags SHALL be demoted to a summarised count (for example "2 flags in
90 days") rather than colouring the current state, and the board SHALL show the as-of
date of the data it is describing.

#### Scenario: Old flag no longer colours the board

- **WHEN** a series' last flag is 145 days old but every point since sits within limits
- **THEN** the series displays its current state with the old flag available only as a
  count, not as the state colour

#### Scenario: As-of date is visible

- **WHEN** a monthly series' newest data is weeks old
- **THEN** the board shows the data's as-of date alongside the state

### Requirement: Warning-range duration

For each series in amber or red the board SHALL show how long it has been in that
range, counted in consecutive sessions at the series' own cadence — sessions, not
calendar days, because the daily-constancy array is not performed every day.

#### Scenario: Consecutive amber sessions counted

- **WHEN** a monthly series' last three instances are all outside tolerance but within
  the action limit
- **THEN** the board shows the series as in the warning range for 3 sessions

#### Scenario: Daily cadence counts sessions too

- **WHEN** a daily-constancy array series' last two sessions are both statistically
  amber with a week between them
- **THEN** the board shows the series as in the warning range for 2 sessions

### Requirement: Representative output panel

For each treatment unit the clinical board SHALL provide a per-energy output readout
that gives, for each instrument with recent data (daily array and MPC): the latest raw
reading, a representative level for today derived from prior data (an exponentially
weighted level including the latest reading, with its standard error), the typical
spread of a single day's reading computed from that series' own trailing residuals, and
a verdict of typical or unusual for how far today's reading sits from the level. The
panel SHALL also show the unit's common-mode output level across energies and whether
the two instruments agree on it for the same day. An instrument is stale when it has
no reading within its expected cadence — 7 days for daily instruments, 45 days for
monthly cadence; stale instruments SHALL show their last-known values with their as-of
dates rather than being silently omitted.

#### Scenario: A typical day reads as typical

- **WHEN** today's daily-array reading sits within the typical spread of the level
- **THEN** the panel shows the reading, the level with its uncertainty, and a typical
  verdict

#### Scenario: An unusual day is flagged against its own spread

- **WHEN** today's reading deviates from the level by more than three times the
  series' own typical spread
- **THEN** the panel flags the reading as unusual with the ratio shown

#### Scenario: Instruments disagree on the common mode

- **WHEN** the daily array and MPC imply different common-mode output shifts for the
  same day beyond their combined spread
- **THEN** the panel marks the disagreement so a device-side offset is not mistaken for
  a machine change

#### Scenario: Stale instrument shows its age

- **WHEN** an instrument has no reading within its expected cadence
- **THEN** the panel shows its last value with the as-of date instead of hiding it

### Requirement: Daily statistical amber rule

The daily statistical amber rule SHALL be: a daily-tier series is amber when each of
its latest two consecutive sessions carries a beyond-limits or CUSUM breach signal,
where consecutive means consecutive sessions regardless of the gap between them. The
rule SHALL satisfy a budget of at most 5% mean amber rate per data-day with no single
day above 10%, and the rule, its measured rate, the budget and the measurement date
SHALL be recorded where the rule is configured. The rule SHALL be re-measured after
the ingest backfill and after any detection-threshold retuning.

#### Scenario: Over-budget candidate is rejected

- **WHEN** a candidate rule's measured rate exceeds the budget (the single-session
  limits/CUSUM rule measured 7.5% mean and 33% on the worst day)
- **THEN** it is not selected and the measurement records the rejection

#### Scenario: Chosen rule is recorded with its evidence

- **WHEN** the two-consecutive-session rule is selected (measured 1.5% mean, 3.7%
  90th-percentile, 6.7% worst day over 180 days, worst unit 2.6%)
- **THEN** the rule, its measured rate, the budget and the measurement date are
  recorded where the rule is configured

### Requirement: Tolerance catalogue

A catalogue page SHALL list, for every tracked clinical test and unit, the tolerance
and action bands in force, their type (absolute/percent), their source, and integrity
flags: zero-width band, missing band, one-sided band, band differing from peer units
running the same test, and absolute/percent type mismatch across peers. The page SHALL
include a reference column of published guideline values (MPPG 8.b) for mapped test
families, driven by a data file rather than code. Access SHALL follow the chart-view
permission.

#### Scenario: One-sided band is visible as one-sided

- **WHEN** a test's tolerance carries an open side
- **THEN** the catalogue shows the bounded side and marks the band one-sided

#### Scenario: Peer mismatch is flagged

- **WHEN** the same test carries different bands on different units of the same class
- **THEN** the catalogue flags the rows that differ from their peers

#### Scenario: Guideline reference is shown where mapped

- **WHEN** a test family has a guideline reference entry
- **THEN** the catalogue shows the reference tolerance and action values beside the
  local band

### Requirement: Weekly physics assessment

The weekly review page SHALL present the assessment view of the clinical board: the
red and amber list with warning-range durations and trend glyphs, links to series
charts, the noise/filter summaries, and a data-coverage summary (per scope area,
readings of tracked series that have no analysis point) — for assessment and triage
only, with no sign-off or approval action. Access SHALL remain restricted to reviewers
as today.

#### Scenario: Reviewer assesses without signing off

- **WHEN** a reviewer opens the weekly assessment
- **THEN** the red/amber list, durations and deep links are shown, and no sign-off
  control is offered

#### Scenario: Coverage gap is visible

- **WHEN** readings of tracked series lack analysis points
- **THEN** the assessment page shows the per-area counts so an ingestion gap is
  visible

#### Scenario: Non-reviewer is denied

- **WHEN** a user without reviewer membership opens the assessment
- **THEN** access is denied

### Requirement: Lookup and export

A lookup surface SHALL let an authorised user find any tracked series — including
series of retired or renamed test lists and lanes outside the current dashboard
default — by unit, name, scope area, tier or period, open its chart, and export the
underlying readings as CSV.

#### Scenario: Retired list is findable

- **WHEN** a physicist searches for a series whose test list was retired
- **THEN** the series is found with its full history and opens its chart

#### Scenario: CSV export carries the readings

- **WHEN** a physicist exports a series for a date range
- **THEN** a CSV of the readings in that range downloads

### Requirement: Lane navigation

The main navigation SHALL reach the clinical board and the MPC board as separate
entries, each gated by the chart-view permission, resolving correctly under the
deployment URL prefix.

#### Scenario: Both lanes reachable and gated

- **WHEN** a permitted user opens the trends-and-analysis menu
- **THEN** clinical and MPC entries appear and resolve to the correct prefixed URLs,
  and both are hidden for users without the permission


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
