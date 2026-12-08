# Myqa Dosimetry Tolerances Specification

## Purpose

Capability promoted from the `myqa-dynamic-taskname-import` OpenSpec change (see
`openspec/changes/archive/...` for design context).

## Requirements

### Requirement: Tolerances not set during setup
The setup command SHALL NOT create or assign Tolerance records. All UnitTestInfo.tolerance_id values SHALL remain NULL after setup. Users configure tolerances manually through QATrack+ admin per unit/test after setup is complete.

This replaces the previous behavior where `get_or_create_tolerance` was called for each test spec, creating Tolerance records from myQA WarnOn/FailOn values. Shared tests cannot have conflicting tolerances across tasks, so automatic assignment is removed.

#### Scenario: Setup creates no tolerances
- **WHEN** setup_myqa_tests completes for any TaskName
- **THEN** no Tolerance records are created and all UnitTestInfo.tolerance_id = NULL

#### Scenario: Retroactive tolerance assignment removed
- **WHEN** a TestList already exists and setup runs again without --force
- **THEN** tolerances are still NOT set (no retroactive assignment)

### Requirement: One-sided myQA limits produce correct verdicts

For numeric conditions whose myQA `BoundingType` is 1 (one-sided bound), the imported
TestInstance's pass/fail SHALL follow the bound direction rather than a symmetric band:
with `LimitTendency = 1` (lower bound) a value at or above `WarnOn` SHALL be ok, at or
above `FailOn` (but below `WarnOn`) SHALL be tolerance, and below `FailOn` SHALL be
action; with `LimitTendency = 2` (upper bound) the same logic applies mirrored below/
above the thresholds. The verdict SHALL match myQA's own evaluation of the same
execution. One-sided conditions SHALL NOT require `Expected` to be present to receive a
verdict. A one-sided condition that declares itself relative (`IsRelative = true`) SHALL
be recorded as `no_tol` with a log line rather than silently mis-evaluated.

#### Scenario: Lower-bound failure is no longer invisible

- **WHEN** a myQA condition with `BoundingType = 1, LimitTendency = 1` reports a value
  below its `FailOn` threshold (for example a gamma/DTA pass rate of 83.9% against a
  90% fail threshold) and the session is imported
- **THEN** the TestInstance is stored with `pass_fail = action` instead of `ok`, and the
  session is not auto-approved

#### Scenario: Lower-bound warning maps to tolerance

- **WHEN** a one-sided lower-bound value falls at or above `FailOn` but below `WarnOn`
- **THEN** the TestInstance is stored with `pass_fail = tolerance`

#### Scenario: Upper-bound warning maps to tolerance

- **WHEN** a one-sided upper-bound value falls at or above `WarnOn` but at or below
  `FailOn` (for example a reading standard deviation between its warn and fail ceilings)
- **THEN** the TestInstance is stored with `pass_fail = tolerance`

#### Scenario: Equal warn and fail leave no warning range

- **WHEN** a one-sided condition has `WarnOn == FailOn` and the value crosses it
- **THEN** the verdict is `action` with no intermediate `tolerance` state

#### Scenario: Relative one-sided conditions are guarded

- **WHEN** a one-sided condition declares `IsRelative = true`
- **THEN** the instance is stored as `no_tol` and a warning is logged, rather than
  evaluating the thresholds as if they were symmetric fractions

### Requirement: One-sided QATrack tolerance bands mirror the verdict

For one-sided conditions the created `Tolerance` SHALL be one-sided — the bounded side
carries `tol_low`/`act_low` (lower bound) or `tol_high`/`act_high` (upper bound)
offset from the reference, and the open side SHALL be `NULL` — such that QATrack+'s own
tolerance evaluation reproduces the same verdict as the import. The reference SHALL be
myQA's `Expected` when present, otherwise the `WarnOn` threshold. Existing symmetric
behaviour (`BoundingType = 2`, and the MPC setup commands that request symmetric
bands) SHALL be unchanged.

#### Scenario: Lower-bound band shape

- **WHEN** a one-sided lower-bound condition with reference 0.9, warn 0.95 and fail 0.9
  is imported
- **THEN** the stored tolerance has `tol_low = 0.05`, `act_low = 0.0` and `NULL` upper
  fields, and evaluating any value through QATrack's tolerance logic yields the same
  ok/tolerance/action split as myQA

#### Scenario: Upper-bound band shape

- **WHEN** a one-sided upper-bound condition is imported
- **THEN** the stored tolerance carries `tol_high`/`act_high` offset from the reference
  with `NULL` lower fields

#### Scenario: Symmetric callers are unaffected

- **WHEN** a two-sided condition is imported, or the MPC setup commands create their
  warn-at-75%-of-threshold bands
- **THEN** the resulting tolerance is symmetric exactly as before this change

### Requirement: Historical one-sided instances re-evaluated on request

A management command SHALL re-evaluate stored TestInstances of affected one-sided
conditions against their own source execution (identified through the session's stored
myQA task id), updating the instance verdict, tolerance snapshot and reference, and
re-running the auto-review rules so session review state follows the corrected
verdicts. The command SHALL be dry-run by default, SHALL list every verdict change it
would make, SHALL be idempotent, and SHALL NOT delete or skip any historical reading.

#### Scenario: Dry-run lists without writing

- **WHEN** the command runs without the apply flag
- **THEN** every verdict that would change is listed with session, test, old and new
  verdict, and no database row is modified

#### Scenario: Apply corrects verdicts and review state

- **WHEN** the command runs with the apply flag
- **THEN** affected instances carry the corrected verdict and tolerance snapshot, and
  sessions whose corrected verdicts include an action are no longer marked fully
  reviewed

#### Scenario: Second run is a no-op

- **WHEN** the command is applied twice
- **THEN** the second run reports zero changes
