## REMOVED Requirements

### Requirement: MPC / RT section deferred

The deferral is superseded now that MPC data is imported and auto-reviewed for
all linacs (QCPump MPC pump). Replaced by the MPC-suite requirement below.

## ADDED Requirements

### Requirement: MPC suites in the daily bundle
The daily QA report SHALL produce, per linac, a single PDF covering the unit's current Daily Constancy Check UTC **and** all of the unit's active MPC UTCs for the window, rendered through one `TestListInstanceDetailsReport` invocation so constancy and MPC TestListInstances interleave chronologically and section per test list, with chart links enabled. Linacs with no MPC UTCs render constancy-only. Linacs with no Daily Constancy UTC are still skipped. The "Daily QA (RTs)" test list SHALL NOT appear in the bundle.

#### Scenario: Bundle contains the Daily Constancy and MPC sections
- **WHEN** the daily report renders for unit "LA524" for a month with daily constancy and daily "MPC: Beam Checks" / "MPC: Enhanced Couch Checks" instances
- **THEN** the PDF contains the Daily Constancy Check TLIs and both MPC suites' TLIs scoped to the window

#### Scenario: Constancy-only unit renders without MPC
- **WHEN** a linac has a current Daily Constancy UTC but no active MPC UTC
- **THEN** the bundle renders constancy-only without error

#### Scenario: RT daily QA stays excluded
- **WHEN** a "Daily QA (RTs)" TLI exists in the window alongside the Daily Constancy and MPC TLIs
- **THEN** the bundle PDF does not include any RT daily QA test rows

### Requirement: MPC bundle summary reporting
The bundle generation summary SHALL list, per rendered linac, the names of the MPC suites included in that linac's PDF.

#### Scenario: Summary records MPC suites
- **WHEN** the daily report runs for a linac whose PDF includes "MPC: Beam Checks"
- **THEN** the rendered entry for that linac includes `"MPC: Beam Checks"` in its MPC suite list
