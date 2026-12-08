# spc-ingest-catchup

## Purpose

Make SPC ingestion complete: readings that reach QATrack after their series' watermark
has passed must still be analysed, a series that receives older readings must be
re-segmented over the merged history, and any remaining coverage gap must be visible —
so the clinical board's states, durations and levels are computed on the full record.

## ADDED Requirements

### Requirement: Backdated readings are ingested

The ingest SHALL analyse every reading of a tracked series that has no analysis point,
including readings whose timestamp is older than the series watermark, bounded by a
lookback to the series' newest held reading. Ingestion SHALL remain idempotent:
re-running it SHALL NOT create a second analysis point for the same reading.

#### Scenario: Session imported after the watermark is analysed

- **WHEN** a session dated before a series' watermark is imported into QATrack (for
  example a batch backfill import) and the ingest runs
- **THEN** the session's readings gain analysis points even though they sit below the
  watermark

#### Scenario: Re-running the ingest does not duplicate

- **WHEN** the ingest runs twice over the same series
- **THEN** each reading has exactly one analysis point

### Requirement: Out-of-order points trigger re-segmentation

When a series receives analysis points older than points it already holds, its stored
segmentation SHALL be rebuilt so baselines, segments and signals reflect the complete
merged history, rather than treating the insertion as a tail append.

#### Scenario: Backfilled history rebuilds the segments

- **WHEN** a catch-up ingest inserts readings older than the series' newest held point
- **THEN** the series is re-segmented over the merged history before its state is
  displayed as current

### Requirement: Data-coverage report

A read-only report SHALL count, per scope area, readings of tracked series that have no
analysis point regardless of watermark, and the weekly assessment SHALL display the
summary so an ingestion gap is visible to physicists.

#### Scenario: Coverage is visible after a backdated import

- **WHEN** a backdated import lands and the coverage report runs before the catch-up
  ingest
- **THEN** the report shows the affected area and reading count, and the assessment
  page displays it

#### Scenario: Clean state reads zero

- **WHEN** every reading of every tracked series has an analysis point
- **THEN** the coverage report and the assessment summary show zero
