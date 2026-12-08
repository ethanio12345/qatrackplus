# spc-web-ui

## Purpose

Supersedes the spc-engine overview requirement's lane/vocabulary wording: after the
clinical-boards change, the SPC web UI is split into a clinical lane (MPPG 8.b
vocabulary: clinical red/amber, source labels, representative-output panel, weekly
assessment) and an MPC lane (machine × energy board with the engine's statistical
vocabulary only), plus the per-machine overview and navigation entries.

## MODIFIED Requirements

### Requirement: Series overview page

The system SHALL provide an overview page at the SPC URL prefix listing tracked series
grouped by machine, showing for each series: the open segment's centre, segment
sigma and clean point count, the provisional/re-estimated/full baseline mode, the latest
per-point signal outcome (ok, warn, action, or insufficient), any noise-changed flag, the
count of filtered values, and the most recent event affecting the series. The page SHALL
support filtering by unit, cadence tier and signal status, SHALL link each series to its
chart view, and SHALL indicate the series' forecast state. Stored forecast state values
SHALL remain ok / amber / red / insufficient / not forecast; on assembled clinical
surfaces the states SHALL be presented with the trend-alert vocabulary ("trend alert
(high)", "trend alert (medium)") rather than the raw colour words, and clinical surfaces
SHALL present only clinical-lane series (the MPC areas are served by the MPC beam-check
board). Series whose segment has fewer points than its tier floor SHALL be shown as
insufficient rather than given a centre or sigma. Access SHALL be restricted to users
with chart-view permission.

#### Scenario: Physicist sees machine state at a glance

- **WHEN** a physicist opens the overview page and filters to one linac
- **THEN** each tracked series for that machine lists its open-segment centre, sigma, point count, baseline mode and latest signal outcome, with a link to its chart

#### Scenario: Short segment is honest

- **WHEN** a series' open segment has 4 clean points on a daily cadence
- **THEN** the overview shows insufficient rather than a centre or sigma

#### Scenario: Unauthorised user cannot open the overview

- **WHEN** a user without chart-view permission opens the overview URL
- **THEN** access is denied

#### Scenario: Lanes never mix on a surface

- **WHEN** the clinical dashboard renders its class tables and machine matrix
- **THEN** MPC-area series are absent (they appear on the MPC beam-check board), and the reverse holds on the MPC board

### Requirement: Navigation integration

The clinical board, the MPC beam-check board, the series overview and the weekly review
SHALL be reachable from the application's main navigation for authorised users: SPC
entries in the trends-and-analysis menu, and a quick-link on the application home page.
Menu entries SHALL follow the same permission gating as the pages they open, and links
SHALL resolve correctly under the deployment's URL prefix.

#### Scenario: Authorised user finds the overview in the menu

- **WHEN** a user with chart-view permission views the main navigation
- **THEN** a SPC entry appears under the trends-and-analysis menu and opens the overview page

#### Scenario: Menu entry hidden without permission

- **WHEN** a user without chart-view permission views the main navigation
- **THEN** no SPC entry appears

#### Scenario: Links work behind the URL prefix

- **WHEN** the application is served under its deployment URL prefix
- **THEN** navigation and overview links resolve to the correct prefixed URLs

#### Scenario: Both boards are named in the navigation

- **WHEN** a user with chart-view permission views the main navigation
- **THEN** entries for the clinical board and the MPC beam-check board are present alongside the series overview
