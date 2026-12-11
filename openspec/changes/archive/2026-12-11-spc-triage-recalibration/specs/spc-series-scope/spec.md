# spc-series-scope

## Purpose

Adds the metric tier classification: sentinel / supporting / diagnostic per
metric family, declarative in scope.yaml. Only sentinel-tier series drive
machine-level clinical state and headline surfaces; supporting series surface
on machine drill-down; diagnostic series (inflection points, leaf interstrip
ratios, AXB shifts) surface only at chart level.

## ADDED Requirements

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
