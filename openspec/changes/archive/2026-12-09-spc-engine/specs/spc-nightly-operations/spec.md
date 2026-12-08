# spc-nightly-operations

## Purpose

Keep the SPC detection engine's cost proportional to new data rather than stored history:
incremental (append-path) evaluation of the open segment, baselines that settle and then
freeze, a rolling full-history verification slice, and a bounded, ordered nightly run.
These requirements extend the detection behaviours specified in the `spc-detection`
delta of this change and are to be folded into that capability when the change archives.

## ADDED Requirements

### Requirement: Append-path evaluation

When a series gains points and no event affecting that series' segmentation has changed,
the system SHALL evaluate only the open segment: it SHALL run change-point search on the
open segment alone, monitor the new points against the current baseline, and SHALL NOT
rewrite points or signals belonging to settled segments. The change-point search's
jump setting SHALL derive from the series' total length and be identical for the
append path and any full re-segmentation of the same series, so both search the
same space. A full re-segmentation of the
series SHALL run only when: an event affecting the series is confirmed, labelled, entered
retroactively, or undone; a physicist requests a recompute; a data correction touches the
series' history; or the rolling verification slice reaches the series. The append path
SHALL produce the same stored segments, baselines, signals and point state as a full
recompute of the same data, and persistence SHALL be diff-limited: recomputing
unchanged state SHALL write nothing.

#### Scenario: Daily ingest stays cheap

- **WHEN** one new point arrives for a daily series whose open segment has 200 settled points
- **THEN** the evaluation touches only the open segment's new state, and no row of any settled segment is rewritten

#### Scenario: Step inside the open segment splits it

- **WHEN** the change-point search on the open segment finds an interior boundary
- **THEN** the open segment is split at that boundary, earlier segments are left untouched, and the new open segment starts a provisional baseline

#### Scenario: Append equals full recompute

- **WHEN** a fixture series is ingested point-by-point via the append path and the same data is recomputed in one full pass
- **THEN** segments, baselines, per-point monitoring state and signals match exactly

### Requirement: Baseline settling and freezing

For each segment the baseline SHALL be re-estimated from the segment's clean points until
the segment reaches its tier settling count (daily 60, weekly 20, monthly 12, quarterly 6
clean points), and SHALL then be frozen: the centre and segment sigma (settle-window standard deviation) are defined as
the Phase I estimate over the segment's first settling-window clean points, and points
beyond that window SHALL NOT change them. After freezing, appending points SHALL NOT
modify any stored field of settled segments or of points already evaluated. Settling
counts SHALL be configuration, not code constants.

#### Scenario: Baseline stops moving once settled

- **WHEN** a daily segment with 60 clean points receives 100 further points
- **THEN** the segment's centre and sigma are unchanged, and the new points are monitored against the frozen baseline

#### Scenario: Settling window still re-estimates

- **WHEN** a daily segment grows from 12 to 59 clean points
- **THEN** the baseline is re-estimated from the segment's clean points and the points inside the settling window are re-evaluated against it

### Requirement: Rolling full-history verification

Each series SHALL record when its full history was last re-segmented. The nightly run
SHALL fully re-segment the series with the oldest verification timestamp, up to a
configured slice size or time budget, whichever comes first, so the whole registry is
re-verified on a fixed cycle. When a full re-segmentation disagrees with the stored
incremental state — a boundary moved or vanished by MORE than the change-point
search's jump tolerance — the system SHALL log the disagreement as
segment drift for the affected series and apply the full result; differences within
the jump tolerance are the approximation working as designed and are not drift.
Drift SHALL be surfaced to the review as an inferred candidate event (one
aggregated event per unit and day, naming the affected series).

#### Scenario: Oldest series verified first

- **WHEN** the nightly verification runs and all series were verified 14 days ago
- **THEN** the slice re-segments the oldest-subset of series within the configured budget, and no series exceeds one full cycle without verification

#### Scenario: Segment drift is surfaced

- **WHEN** a full re-segmentation finds a boundary the append path did not, beyond the jump tolerance
- **THEN** the disagreement is logged as segment drift for that series, the full result is stored, and an aggregated candidate documents the drift for the review surface

#### Scenario: Within-jump differences are not drift

- **WHEN** the full re-segmentation places a boundary within the jump tolerance of the stored boundary (e.g. three points on a long series)
- **THEN** the stored full result is applied silently and no drift is reported

### Requirement: Bounded, ordered nightly execution

The nightly heavy job SHALL process series in order of most recent data first for
incremental work and oldest verification first for the verification slice, SHALL stop at a
configured time budget and resume the remainder on the next run without duplicating work,
and SHALL run detached from the request/task queue (the queue kills long tasks). Both the
15-minute ingest and the nightly run SHALL use the same detection services.

#### Scenario: Budget stops and resumes cleanly

- **WHEN** the nightly budget expires with series still pending
- **THEN** the run stops without partial series state, records its progress, and the next run resumes with the remaining series in the same order

#### Scenario: Ingest never blocks on the queue timeout

- **WHEN** machines report a morning's worth of MPC sessions at once
- **THEN** each 15-minute ingest cycle completes well inside the task-queue timeout because per-series work is limited to the open segment
