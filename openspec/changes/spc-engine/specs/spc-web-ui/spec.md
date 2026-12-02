# spc-web-ui

## Purpose

Make the SPC engine's stored state visible in the QATrack+ web application: a per-machine
series overview page and navigation entries, so physicists can see segments, baselines,
signals and events without database access. The per-series chart requirement remains owned
by the `spc-reporting` delta of this change; this capability covers the overview surface
and how both are reached.

## ADDED Requirements

### Requirement: Series overview page

The system SHALL provide an overview page at the SPC URL prefix listing tracked series
grouped by machine, showing for each series: the open segment's centre, moving-range
sigma and clean point count, the provisional/re-estimated/full baseline mode, the latest
per-point signal outcome (ok, warn, action, or insufficient), any noise-changed flag, the
count of filtered values, and the most recent event affecting the series. The page SHALL
support filtering by unit, cadence tier and signal status, SHALL link each series to its
chart view, and SHALL indicate forecast state as "not forecast yet" until forecasting is
available. Series whose segment has fewer points than its tier floor SHALL be shown as
insufficient rather than given a centre or sigma. Access SHALL be restricted to users with
chart-view permission.

#### Scenario: Physicist sees machine state at a glance

- **WHEN** a physicist opens the overview page and filters to one linac
- **THEN** each tracked series for that machine lists its open-segment centre, sigma, point count, baseline mode and latest signal outcome, with a link to its chart

#### Scenario: Short segment is honest

- **WHEN** a series' open segment has 4 clean points on a daily cadence
- **THEN** the overview shows insufficient rather than a centre or sigma, and the forecast column reads not forecast yet

#### Scenario: Unauthorised user cannot open the overview

- **WHEN** a user without chart-view permission opens the overview URL
- **THEN** access is denied

### Requirement: Navigation integration

The series overview and (once implemented) the weekly review SHALL be reachable from the
application's main navigation for authorised users: a SPC entry in the trends-and-analysis
menu, and a quick-link on the application home page. Menu entries SHALL follow the same
permission gating as the pages they open, and links SHALL resolve correctly under the
deployment's URL prefix.

#### Scenario: Authorised user finds the overview in the menu

- **WHEN** a user with chart-view permission views the main navigation
- **THEN** a SPC entry appears under the trends-and-analysis menu and opens the overview page

#### Scenario: Menu entry hidden without permission

- **WHEN** a user without chart-view permission views the main navigation
- **THEN** no SPC entry appears

#### Scenario: Links work behind the URL prefix

- **WHEN** the application is served under its deployment URL prefix
- **THEN** navigation and overview links resolve to the correct prefixed URLs
