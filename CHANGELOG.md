# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.4.0] - 2026-12-12

### Changed

These changes apply only when a decision engine scores the categories:

- **Lower energy use while the scene is calm**: at levels none and low, the wait between two analyses doubles after every
  analysis that leaves all the levels unchanged: at level none 4, 8, 16 minutes when active and 8, 16, 32, 60 when idle;
  at level low 2, 4, 8 and 4, 8, 16, 30. Any change of a level, a lower reading waiting for its confirmation and the
  occupancy sensor turning on start again from the first value. From medium up it stays 1 minute.
- **Behaviour change**: at level none the first wait is 4 minutes instead of 2 (8 instead of 10 when idle), and a new
  risk can be seen up to 16 minutes later (60 when idle).
- The problem sensor turns on after 75 minutes without a successful analysis instead of 15, above the longest wait.

## [1.3.0] - 2026-12-10

### Changed

These changes apply only when a decision engine scores the categories and a text engine writes the texts:

- **Fewer AI Task calls**: the text engine is no longer called when every level is 0. Above 0 it has its own schedule,
  separate from the decision engine: at once when the risk rises, then every 10 (30 when idle), 5, 2 or 1 minutes at
  level low, medium, high or critical. The refresh button calls it at any level above 0.
- **Behaviour change**: levels, card and alerts are updated as soon as the decision engine answers. The text engine runs
  afterwards and then updates the summary and the recommended action; until then they contain the standard text, and so
  do the alerts.

## [1.2.1] - 2026-12-09

### Fixed

- The card now really hides the confidence bar, the recommended action and the refresh button when they do not apply:
  their styles overrode the `hidden` attribute.

## [1.2.0] - 2026-12-09

Until you change the options the analysis stays the same: single AI call, same prompt, same entities. Only the evidence
snapshots change (see *Changed*).

### Added

- **Separate engines**: an optional second AI Task entity writes the summary and the recommended action.
- **Decision engine**: the categories can be scored by any action that answers scored questions about images. The
  probability of each level is an attribute of the category sensors.
- **Faster schedule for the decision engine**: every 1–10 minutes instead of 1–60, with its own retry, occupancy and
  problem sensor times. The AI Task schedule is unchanged, and also applies while the fallback replaces it.
- **Custom prompt**: edit the rules given to the AI; scale and output format stay protected.
- Attributes `category_engine` (risk level) and `text_engine` (AI engine).
- README badge with the downloads of the latest release.

### Changed

- **Behaviour change**: evidence snapshots are saved only when the risk rises to high or critical, once per rise, instead
  of at every high or critical reading.
- The options form groups the engines and the prompt in two sections.
- The card hides the confidence bar when the levels come from a decision engine.
- Every release now includes `hazard_analysis.zip`, and HACS installs from it (the default branch is no longer
  offered). HACS can now show how many times the integration has been downloaded.

### Note

- Levels obtained with different engines or prompts may not be comparable.

## [1.1.0] - 2026-11-25

### Changed

- **Privacy**: evidence snapshots are now opt-in (off by default). Existing entries keep the choice stored in
  their options; otherwise saving is turned off.
- **Privacy**: snapshots are saved in the private folder `/config/hazard_analysis/evidence` instead of the Media
  folder, which every user can browse. Existing images are not moved.
- Default retention is 15 days instead of 30. **The images already in the Media folder expire with it: those
  older than 15 days are deleted at the first start after the update.**
- The cleanup also runs at startup and when saving is off, and deletes only files created by the integration.

### Added

- Options `evidence_retention_days` (1–365) and `evidence_path` (refused inside a media folder or `www`).

### Fixed

- A snapshot that cannot be written no longer prevents the alert.

## [1.0.0] - 2026-11-15

First public release.

- AI hazard analysis of one to four cameras through any AI Task entity with image support: fire, smoke,
  flood, accident and other hazards scored 0-4, confidence, summary and recommended action, active
  incidents and visible precursors.
- Validation and clamping of the AI response, hard timeout, optional fallback engine.
- Hysteresis: immediate escalation, de-escalation after two consecutive lower readings.
- Dynamic schedule by risk level, occupancy and working hours; extra analysis on occupancy.
- Optional environment sensors as corroborating evidence.
- Persistent notification and optional push notifications on high and critical risk.
- Evidence snapshots in the Media folder, kept 30 days.
- Bundled `hazard-analysis-card` dashboard card, loaded automatically, with a visual editor.
- English and Italian.
