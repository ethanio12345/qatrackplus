# spc-series-scope

## Purpose

Define which measured series in QATrack+ are tracked by the SPC engine, how series
identity (including derived series) survives test-list changes over time, and which
values are excluded as implausible before any statistical use.

## Requirements

### Requirement: Tracked series registry

The system SHALL maintain a registry of tracked series, each identified by unit,
test and a derived-kind marker (raw measurement, bank-residual or deviation), with a
cadence tier (daily, weekly, monthly, quarterly) and an enabled/disabled flag. A
numeric, non-skipped TestInstance recorded for a tracked combination SHALL be
appended to that series. Beam energy SHALL be treated as a grouping attribute derived
from the test name, not as part of series identity.

#### Scenario: New measurement joins its series
- **WHEN** a TestInstance with a numeric value and `skipped=False` is recorded for a tracked unit/test combination (e.g. Outback 2362, MPC 6X Beam Output Change)
- **THEN** the value, timestamp and pass/fail are appended to that unit/test series in work-completed order

#### Scenario: Untracked or non-numeric results are ignored
- **WHEN** a TestInstance belongs to an untracked test list, or carries no numeric value (string/boolean/upload tests, skipped instances, in-progress sessions)
- **THEN** no series data is created or updated for it

### Requirement: Derived series

For configured transforms the system SHALL maintain derived series alongside their
sources: each individual MLC leaf's deviation from its bank mean for that session,
deviation-from-nominal for angle-indicator tests, and symmetry expressed as deviation
rather than ratio. Creating a derived series SHALL NOT create, split or duplicate raw
history, and the transform definition SHALL be recorded so recomputation is
reproducible.

#### Scenario: Leaf residual computed per session
- **WHEN** a Collimation Devices session containing individual leaf rows is ingested for a machine
- **THEN** each leaf's raw offset and its leaf-minus-bank-mean residual for that session are recorded as two series values sharing the one source measurement

### Requirement: Series identity survives list migrations

Series identity SHALL be based on unit and test (plus derived kind), not on the test
list or unit test collection, so that renaming a list, replacing a list with a new
version, or moving a test between lists SHALL NOT create a new series or split
history.

#### Scenario: List replaced by a new version
- **WHEN** a unit starts recording chamber constancy under the new Quarterly list instead of the retired Q list, for the same test
- **THEN** the new measurements continue the same series with unbroken history

### Requirement: Plausibility filtering before statistical use

Each tracked series SHALL apply a plausibility filter (physical-range and robust
outlier rules) to incoming values. Implausible values SHALL be excluded from
baselines, signals and forecasts but SHALL be retained in the record and surfaced for
review.

#### Scenario: Garbage value excluded but visible
- **WHEN** an MPC 6X Beam Output Change of 83.49 % is ingested (physical range ±5 %)
- **THEN** the value is excluded from baseline estimation and forecasting, is marked as filtered, and appears in the review surface as an excluded point

### Requirement: Individual MLC leaf tracking

Individual MLC leaf results from MPC Collimation Devices checks SHALL be imported as
TestInstances in a dedicated shared test list of 480 tests per session (360 leaf
positions across three MLC positions and two banks, plus 120 backlash-leaf values).
Leaf data arrives at the Collimation Devices cadence (weekly to monthly,
machine-dependent). Each (unit, leaf, bank, position) SHALL be tracked as a raw
series, with the leaf-minus-bank-mean residual for that session as the primary
charted quantity.

#### Scenario: Leaf results imported and residual computed
- **WHEN** a Collimation Devices check containing individual leaf rows is imported for a machine
- **THEN** each leaf value is stored, and each leaf series records both the raw offset and the leaf-minus-bank-mean residual for that session

### Requirement: New lists must not alter existing reports

The leaf test list and its unit test collections SHALL be invisible to every
pre-existing report selection rule: the daily QA bundle (MPC-prefixed UTC resolver),
the monthly linac QA archive selection (canonical-frequency + has-data rule), the
trend and compliance scope rules, and due/overdue reporting. This SHALL be enforced
by configuration (list naming outside the `MPC: ` prefix, a non-canonical frequency,
`auto_schedule=False`) and pinned by regression tests.

#### Scenario: Leaf list absent from the daily bundle
- **WHEN** the daily bundle resolves a unit's MPC UTCs
- **THEN** the leaf UTC is not among them and the rendered bundle is unchanged

#### Scenario: Leaf list absent from the monthly archive
- **WHEN** the monthly archive selects UTCs for a linac that has recent leaf data
- **THEN** the leaf UTC is not selected and no leaf PDF is produced

#### Scenario: Leaf UTC never due
- **WHEN** due/overdue rows are computed for the unit
- **THEN** the leaf UTC has no due date and never appears as overdue

### Requirement: Scope inclusions and exclusions

The tracked scope SHALL include: MPC daily metrics for all beams and machines
(including LA317); MPC individual leaves; Daily Constancy Check metrics including the
DXR kV filter outputs; ExacTrac daily, weekly and monthly metrics; CT daily, monthly
and quarterly image-quality metrics; MRI daily metrics; monthly linac dosimetry, MLC,
IGRT, mechanical and standard-PSQA metrics; and quarterly Sr-90 chamber constancy
metrics. HDR pretreatment QA and string/boolean-only lists SHALL be excluded.

#### Scenario: DXR kV outputs are tracked
- **WHEN** a DXR 75 kV Dose Output value is recorded within the Daily Constancy Check list
- **THEN** it joins the DXR 75 kV Dose Output series

#### Scenario: HDR excluded
- **WHEN** an HDR pretreatment QA test list instance is completed
- **THEN** no SPC series is created or updated for it


### Requirement: Metric tier classification

Every tracked series SHALL carry a review tier — sentinel, supporting, or
diagnostic — resolved from declarative per-area rules in scope.yaml (family
name patterns with defaults: unknown families classify as supporting). The
tier SHALL gate presentation, never ingestion or statistics: machine-level
clinical state SHALL be the worst state over sentinel-tier series only;
supporting-tier series SHALL appear on the machine page and in the review
headline when acute; diagnostic-tier series SHALL appear only on the machine
page's full listing and their own charts. The sentinel set per treatment
machine SHALL be small by construction — the beam output, beam quality, and
flatness/symmetry aggregates per beam.

#### Scenario: Inflection point cannot amber a machine
- **WHEN** a DQA3 inflection-point series goes amber while every sentinel series on the machine is green
- **THEN** the machine's clinical state stays green and the inflection series appears only in the machine page's diagnostic listing

#### Scenario: Drifting output ambers the machine
- **WHEN** a sentinel-tier 9MeV dose output series turns amber with an upward trend
- **THEN** the machine's clinical state shows amber sourced to that sentinel series

#### Scenario: Unknown family defaults safely
- **WHEN** a new test list introduces a metric family with no configured tier
- **THEN** the series classifies as supporting and remains visible on the machine page
