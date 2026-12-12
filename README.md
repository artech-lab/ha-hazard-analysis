# Hazard Analysis

[![HACS Default](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub release](https://img.shields.io/github/v/release/artech-lab/ha-hazard-analysis)](https://github.com/artech-lab/ha-hazard-analysis/releases)
[![Downloads](https://img.shields.io/github/downloads/artech-lab/ha-hazard-analysis/total)](https://github.com/artech-lab/ha-hazard-analysis/releases)
[![Downloads of the latest release](https://img.shields.io/github/downloads/artech-lab/ha-hazard-analysis/latest/total)](https://github.com/artech-lab/ha-hazard-analysis/releases/latest)
<!-- Enable when hazard_analysis appears in https://analytics.home-assistant.io/custom_integrations.json
[![Active installations](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json&query=%24.hazard_analysis.total&label=installations&logo=home-assistant&color=41BDF5&cacheSeconds=21600)](https://analytics.home-assistant.io/custom_integrations.json)
-->
[![Validate](https://github.com/artech-lab/ha-hazard-analysis/actions/workflows/validate.yml/badge.svg)](https://github.com/artech-lab/ha-hazard-analysis/actions/workflows/validate.yml)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)

Download counts come from the GitHub releases, which HACS installs; active installations, once listed, from the Home
Assistant instances that share their analytics.

**AI safety monitoring for a lab, workshop or garage** from the cameras you already have. An AI vision
model looks at the area on a dynamic schedule, scores five hazard categories from 0 to 4, explains why
and suggests what to do. Pick the cameras and the AI engine, add the card: no helpers, no templates, no
automations, no YAML.

The interface is available in English and Italian; the AI writes its summary in the language of Home
Assistant.

<img src="https://raw.githubusercontent.com/artech-lab/ha-hazard-analysis/main/images/card.png" alt="The card with demo data, light and dark theme" width="760">

## How it works

```text
cameras + environment sensors  →  AI Task (vision model)  →  validation  →  hysteresis
                               →  entities, alerts, evidence snapshots  →  next analysis in 1-60 min
```

One package contains every step:

- **Analysis** — the integration sends the camera images and the optional sensor readings to an
  [AI Task](https://www.home-assistant.io/integrations/ai_task/) entity with a detailed safety prompt and a
  structured output: `fire`, `smoke`, `flood`, `accident`, `other` (0–4), `confidence` (0–10), a summary and a
  recommended action. Both **active incidents** and **visible precursors** are scored: a soldering iron left on
  next to cardboard, a LiPo charging unattended, a blocked exit, cables across a walkway, liquids on powered
  electronics.
- **Robustness** — out-of-range numbers are clamped (a 7 becomes 4: fail-safe towards an alarm), a missing or
  non-numeric field discards the answer and keeps the previous values, every call has a hard **3-minute
  timeout** and an optional **fallback engine** takes over when the main one is down, fails or hangs.
- **Hysteresis** — a higher level is applied at once; a lower one only after **two consecutive** lower readings,
  so two engines or two frames that disagree do not make the alarm flicker.
- **Dynamic schedule** — the higher the risk, the more often it looks (see [Schedule](#schedule)).
- **Alerts** — a persistent notification on *high* and *critical*, optional push notifications with the camera
  image, and a "cleared" message when the risk goes back down.
- **Evidence (opt-in)** — when the risk rises to *high* or *critical* a snapshot of every camera can be saved in a private folder;
  off by default (see [Privacy](#privacy)).
- **Dashboard card** — served and loaded by the integration itself: no dashboard resource to add, and it is
  always the version that matches the integration.

## Requirements

- Home Assistant 2025.8 or newer.
- One to four `camera` entities looking at the same area.
- An **AI Task entity that accepts images**, from any AI integration: for example
  [Ollama](https://www.home-assistant.io/integrations/ollama/) with a vision model (local),
  [OpenAI](https://www.home-assistant.io/integrations/openai_conversation/),
  [Google Gemini](https://www.home-assistant.io/integrations/google_generative_ai_conversation/) or
  [Anthropic](https://www.home-assistant.io/integrations/anthropic/). Add an *AI Task* service to that
  integration if it has none yet.

> **Privacy** — the camera images go to **every engine you select**; with a cloud provider they leave your network at every analysis. A local model
> (Ollama) keeps them at home. Tell the people who work in the monitored area.

## Installation

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=artech-lab&repository=ha-hazard-analysis&category=integration)

1. In HACS (*Marketplace* from Home Assistant 2026.11) search for **Hazard Analysis**.
2. Download it and restart Home Assistant.

Manual alternative: copy `custom_components/hazard_analysis` into your `custom_components` folder and restart.

## Setup

[![Open your Home Assistant instance and start setting up Hazard Analysis.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=hazard_analysis)

1. *Settings → Devices & services → Add integration → Hazard Analysis*.

   | Field | Description |
   | --- | --- |
   | Name | Device name and prefix of the entity IDs (default `Hazard monitor`). |
   | Cameras | One to four views of the same area, analysed together. |
   | AI Task entity | Pre-filled with the first AI Task entity that accepts images. |
   | Occupancy sensor | Optional. Triggers an extra analysis when the area becomes occupied and enables the faster schedule. |
   | Area description | Optional context for the AI, e.g. *electronics lab with soldering stations and a 3D printer*. |
   | Save evidence snapshots | Off by default, see [Privacy](#privacy). |

2. In a dashboard: *Add card → Hazard Analysis*. The card finds its entities by itself.

   ```yaml
   type: custom:hazard-analysis-card
   entity: sensor.hazard_monitor_risk_level
   ```

The first analysis runs 30 seconds after setup. Add one entry per area to monitor.

### Options

*Settings → Devices & services → Hazard Analysis → Configure* also offers:

| Option | Description |
| --- | --- |
| Engines | Who scores the categories and who writes the texts, see [Engines](#engines). |
| Fallback AI Task entity | In *Engines*. Used when another engine is unavailable, fails or does not answer within 3 minutes (for example a cloud model behind a local one). |
| Prompt | Your own rules for the AI, see [Custom prompt](#custom-prompt). |
| Working hours entity | A Workday binary sensor, a `schedule` or any on/off entity: while on, the faster schedule applies. |
| Environment sensors | PM10/PM2.5, CO2, CO, VOC, temperature, smoke, gas or leak sensors of the area. They are given to the AI with reference ranges, as corroboration only: a sensor alone never raises a score. |
| Push notification services | `notify` services that receive the alerts, e.g. `mobile_app_phone`. The image of the first camera is attached. |
| Save evidence snapshots | Off by default, see [Privacy](#privacy). |
| Evidence retention | Days before the snapshots are deleted, 1–365 (default 15). |
| Evidence folder | Optional absolute path; default `/config/hazard_analysis/evidence`. |

### Card options

| Option | Default | Description |
| --- | --- | --- |
| `entity` | — | **Required.** The risk level sensor. |
| `name` | "Area hazards" (localized) | Card title. |
| `show_summary` | `true` | AI summary. |
| `show_recommendation` | `true` | Recommended action, hidden when no action is needed. |
| `show_confidence` | `true` | Confidence bar, always hidden with the [decision engine](#decision-engine). |
| `show_refresh` | `true` | Button for a new analysis; it spins while one is running. |

The subtitle tells how fresh the analysis is and turns orange when the last attempt failed or no analysis
succeeded for too long (see [Schedule](#schedule)). "De-escalating · awaiting confirmation" appears while a lower reading waits for
its confirmation. Tap the header, a category, the action or the confidence bar to open the related entity.

<img src="https://raw.githubusercontent.com/artech-lab/ha-hazard-analysis/main/images/card-it.png" alt="The card in Italian, demo data" width="760">

## Entities

Entity IDs are always in English (shown here with the default name); displayed names follow the language of
Home Assistant.

| Entity | Description |
| --- | --- |
| `sensor.hazard_monitor_risk_level` | `none`, `low`, `medium`, `high` or `critical`: the highest category. Attributes: `level` (0–4), `levels`, `category_engine` (`ai_task` or `decision`: what produced the last reading). |
| `sensor.hazard_monitor_fire`, `_smoke`, `_flood`, `_accident`, `_other` | Level of each category, 0–4. With the decision engine, attribute `probabilities`: the probability of each level. |
| `sensor.hazard_monitor_confidence` | Clarity of the evidence, 0–10. |
| `sensor.hazard_monitor_summary` | Why the levels are what they are. |
| `sensor.hazard_monitor_recommendation` | Corrective action. Attribute `action_required`. |
| `sensor.hazard_monitor_last_analysis` | Time of the last successful analysis. |
| `binary_sensor.hazard_monitor_hazard` | `on` (unsafe) at level 3 or more. |
| `binary_sensor.hazard_monitor_problem` | `on` when the last attempt failed or nothing succeeded for too long: 90 minutes, 75 with the decision engine. Attributes `last_error`, `last_attempt`. |
| `binary_sensor.hazard_monitor_analyzing` | `on` while an analysis is running. |
| `binary_sensor.hazard_monitor_deescalation_pending` | `on` while a lower reading waits for confirmation. |
| `button.hazard_monitor_analyze_now` | Runs an analysis right away. |
| `switch.hazard_monitor_monitoring` | Pauses the automatic analyses (the button still works). |
| `sensor.hazard_monitor_analysis_duration` | Diagnostic: duration of the last attempt. |
| `sensor.hazard_monitor_ai_engine` | Diagnostic, disabled by default: the engine that assigned the levels. Attribute `text_engine`: the one that wrote the texts. |

Levels, texts and timestamps are stored and survive restarts. Use the entities in your own automations, for
example to switch off a smart plug when `sensor.hazard_monitor_fire` reaches 3.

## Engines

By default one AI Task entity does everything in a single call. The *Engines* section of the options splits the two
roles:

| Categories | Text engine | What happens |
| --- | --- | --- |
| Generative (AI Task) | empty | One call returns levels, confidence, summary and recommended action (default). |
| Generative (AI Task) | another entity | The main entity assigns the levels, then the text engine explains them. |
| Decision | empty | The decision engine assigns the levels; the integration writes a short standard text. |
| Decision | an entity | The decision engine assigns the levels; the text engine explains them afterwards, [on its own schedule](#text-engine-after-the-decision-engine). |

If the text engine fails, the fallback entity is tried, then the standard text: the levels are applied in any case.

### Decision engine

Any Home Assistant action that accepts `questions` and `images`, answers *scored questions* and returns a response. The
list offers the ones found; you can also type the name of another one as `domain.action`. Each analysis is one request
with all the cameras and five questions, one per category, whose five levels are concrete situations.

- The level comes from the probabilities: the highest one that, together with those above it, reaches 50 %. An answer
  split between *none* and *critical* is *critical*.
- The card hides the confidence bar: the value says how sure the engine is, not how clear the evidence is. The sensor
  remains.
- Without a text engine the summary only lists the levels.
- With one, levels, card and alerts do not wait for it: they start with the same standard text, then the summary and the
  recommended action are updated. Alerts are not sent again.
- If it fails, only the **fallback AI Task entity** answers, with a complete call. To use the main entity, select it as
  the fallback too.

### Custom prompt

Turn on *Use a custom prompt* in the *Prompt* section and edit the text, which starts as the default rules. It applies
to every engine; turning it off restores the default and keeps your text. Three placeholders insert the current data:

| Placeholder | Content |
| --- | --- |
| `[[views]]` | Numbered list of the camera views. |
| `[[area]]` | Area description; nothing if it is empty. |
| `[[sensors]]` | Sensor readings, followed by the 0–4 scale (without it for the decision engine). |

You can move them; if one is missing, its block is added at the end. The output format and language are always added by
the integration, so a custom prompt cannot break the answer.

> Levels obtained with different engines or prompts may not be comparable.

## Schedule

Minutes between two analyses, by the current highest level. *Active* means occupied or working hours, *idle* is the
24/7 baseline; without an occupancy or working hours entity *active* always applies.

| Level | AI Task, active | AI Task, idle | Decision engine, active | Decision engine, idle |
| --- | --- | --- | --- | --- |
| none (0) | 15 | 60 | 4 → 8 → 16 | 8 → 16 → 32 → 60 |
| low (1) | 10 | 30 | 2 → 4 → 8 | 4 → 8 → 16 → 30 |
| medium (2) | 5 | 5 | 1 | 1 |
| high (3) | 2 | 2 | 1 | 1 |
| critical (4) | 1 | 1 | 1 | 1 |

To save the energy of the inference, the decision engine slows down while the scene is calm: at levels none and low the
wait doubles after every analysis that leaves all the levels unchanged, up to the last value of the row. Any change of a
level, a lower reading waiting for its confirmation and the occupancy sensor turning on go back to the first value.

| | AI Task | Decision engine |
| --- | --- | --- |
| Extra analysis when the occupancy sensor turns on: at most one every | 10 min | 2 min |
| Next attempt after a failure: within | 5 min | 2 min |
| Problem sensor on without a successful analysis for | 90 min | 75 min |

While the fallback AI Task entity stands in for a failed decision engine, the AI Task values apply, until the decision
engine answers again.

### Text engine after the decision engine

To keep the load low, a text engine that follows the decision engine is not called at every analysis:

| Level | Active | Idle |
| --- | --- | --- |
| none (0) | never | never |
| low (1) | 10 | 30 |
| medium (2) | 5 | 5 |
| high (3) | 2 | 2 |
| critical (4) | 1 | 1 |

These are the minimum minutes from the end of the previous call, checked after each decision. When the highest level
rises above the last one explained, and when you press the refresh button with a risk present, it is called at once.

## Scoring

| Level | Label | Meaning |
| --- | --- | --- |
| 0 | none | No visible evidence, sensors normal |
| 1 | low | Minor issue or latent precursor |
| 2 | medium | Notable risk or credible escalation path |
| 3 | high | Serious and immediate danger |
| 4 | critical | Severe, life-threatening condition |

The prompt asks the model to score only direct visual evidence, never the mere presence of people or objects,
to rate any visible flame at least *medium* (at least *high* in a workshop or industrial setting), to keep
post-accident signs (a person on the floor, displaced PPE, a fallen ladder) above zero and to treat sensors as
corroboration only. Confidence measures how clear the evidence is, not how safe the scene is.

> A decision aid, not a certified safety system: it does not replace smoke detectors, gas detectors,
> emergency procedures or people. AI models can miss hazards and can see hazards that are not there.

## Privacy

- **Default** — evidence snapshots are **off**: no image is written and no folder is created. Turn on
  *Save evidence snapshots* during setup or in the options to save one image per camera when the risk
  rises to *high* or *critical*: once per rise, not at every reading while it stays there.
- **Location** — `/config/hazard_analysis/evidence`, outside the Media folder and `www`: the images are not
  shown in the media browser or the card, not attached to notifications and not served over HTTP. Read them
  through file access to the configuration folder (for example the Samba or SSH app). They are included in
  backups of that folder. *Evidence folder* sets another absolute, writable path; paths inside a media folder
  or `www` are refused.
- **Retention** — *Evidence retention* (default 15 days, 1–365). Expired snapshots are deleted at startup and
  once a day, even when saving is off. Only files created by the integration are deleted, recognised by name.
- **After a change** — changing the folder moves nothing; the snapshots in the previous one still expire.
  Removing a monitor stops its cleanup: delete its remaining snapshots by hand.
- **Updating from 1.0** — saving is turned off unless the options had been saved with it on. The images already
  in the Media folder `hazard_analysis` stay there, visible to every user, until they expire with the new
  retention; delete them by hand to remove them earlier.
- **Other images** — push notifications link to the live camera image through the authenticated camera proxy.
  Every engine that is called receives the camera images: main, fallback, text and decision engine (see
  [Requirements](#requirements)).

## Troubleshooting

- **The card is not in the card picker** — reload the browser page once after installing or updating.
- **"No AI Task entity with image support"** — add an AI integration and an *AI Task* service with a vision
  model, then add Hazard Analysis again.
- **`binary_sensor.…_problem` is on** — its `last_error` attribute tells why: timeout, unavailable engine,
  invalid response. Small local models sometimes return incomplete JSON; a larger model or a fallback engine
  helps. Slow answers usually mean the GPU is busy with other AI tasks.
- **Something else** — attach the diagnostics (*device page → ⋮ → Download diagnostics*; they contain no
  images, texts or entity IDs of cameras) to a [new issue](https://github.com/artech-lab/ha-hazard-analysis/issues).

## Contributing

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements_test.txt
scripts/check.sh
```

The version lives only in `manifest.json`; pushing a new one to `main` publishes the release once the checks
pass.

## License

Copyright © 2026 The ha-hazard-analysis contributors. Released under the
[GNU General Public License v3.0 or later](LICENSE).
