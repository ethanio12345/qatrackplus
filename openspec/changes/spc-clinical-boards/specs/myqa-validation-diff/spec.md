# myqa-validation-diff (delta)

## ADDED Requirements

### Requirement: One-sided threshold comparison

The validation diff SHALL compare one-sided myQA thresholds against the QATrack+
tolerance on the bounded side: for a lower bound, `WarnOn` against `tol_low` and
`FailOn` against `act_low`; for an upper bound, `WarnOn` against `tol_high` and `FailOn`
against `act_high`. A one-sided condition whose QATrack band is missing or disagrees on
the bounded side SHALL be reported as a tolerance diff instead of being silently
skipped. Symmetric comparisons SHALL be unchanged.

#### Scenario: One-sided mismatch detected

- **WHEN** a myQA one-sided condition's `FailOn` disagrees with the QATrack tolerance's
  bounded action field
- **THEN** the diff reports a tolerance mismatch for that condition

#### Scenario: Matching one-sided conditions pass quietly

- **WHEN** a one-sided condition's QATrack band agrees with myQA on the bounded side
- **THEN** no tolerance diff is reported for it

#### Scenario: Symmetric comparison unchanged

- **WHEN** a two-sided condition is validated
- **THEN** the comparison behaves exactly as before this change
