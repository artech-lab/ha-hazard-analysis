# SPDX-License-Identifier: GPL-3.0-or-later
"""Constants for the Hazard Analysis integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

DOMAIN: Final = "hazard_analysis"
DEFAULT_NAME: Final = "Hazard monitor"

# Bundled dashboard card
CARD_FILENAME: Final = "hazard-analysis-card.js"
CARD_URL: Final = f"/{DOMAIN}/{CARD_FILENAME}"

# Config entry keys
CONF_CAMERAS: Final = "cameras"
CONF_AI_TASK: Final = "ai_task_entity"
CONF_FALLBACK_AI_TASK: Final = "fallback_ai_task_entity"
CONF_OCCUPANCY: Final = "occupancy_entity"
CONF_WORKDAY: Final = "workday_entity"
CONF_ENV_SENSORS: Final = "environment_sensors"
CONF_AREA_DESCRIPTION: Final = "area_description"
CONF_NOTIFY: Final = "notify_services"
CONF_SAVE_EVIDENCE: Final = "save_evidence"
CONF_EVIDENCE_RETENTION: Final = "evidence_retention_days"
CONF_EVIDENCE_PATH: Final = "evidence_path"
CONF_CATEGORY_ENGINE: Final = "category_engine"
CONF_DECISION_ACTION: Final = "decision_action"
CONF_DECISION_MODEL: Final = "decision_model"
CONF_TEXT_AI_TASK: Final = "text_ai_task_entity"
CONF_USE_CUSTOM_PROMPT: Final = "use_custom_prompt"
CONF_CUSTOM_PROMPT: Final = "custom_prompt"

CONFIG_VERSION: Final = 2

MAX_CAMERAS: Final = 4

# ------------------------------------------------------------------ hazards
# Order used by the prompt, the entities and the card.
HAZARDS: Final = ("fire", "smoke", "flood", "accident", "other")
LEVELS: Final = ("none", "low", "medium", "high", "critical")
MAX_LEVEL: Final = 4
MAX_CONFIDENCE: Final = 10
ALERT_LEVEL: Final = 3  # "high": push alert, evidence snapshots, hazard binary sensor on
MAX_TEXT: Final = 255  # Home Assistant state length limit

# ------------------------------------------------------------------ cadence


@dataclass(frozen=True, slots=True)
class CadenceProfile:
    """How often an engine is called, in minutes (the scheduler checks once a minute).

    ``active`` and ``idle`` hold the time between two analyses by the current
    highest level. "active" applies when the occupancy or workday entity is on
    (or when neither is configured); "idle" keeps a slower 24/7 baseline. From
    "medium" up the two coincide: a real risk is urgent at any hour.

    With ``active_max`` and ``idle_max`` the time doubles at every analysis in
    a row that leaves the levels unchanged, up to these limits: a calm scene is
    looked at less and less often, and any change goes back to the table.
    """

    name: str
    active: tuple[int, int, int, int, int]
    idle: tuple[int, int, int, int, int]
    occupancy_cooldown: int  # between two analyses, for the extra one when the area becomes occupied
    retry: int  # after a failed analysis
    stale: int  # no successful analysis for this long -> problem sensor on
    active_max: tuple[int, int, int, int, int] | None = None
    idle_max: tuple[int, int, int, int, int] | None = None


CADENCE_AI_TASK: Final = CadenceProfile(
    name="ai_task",
    active=(15, 10, 5, 2, 1),
    idle=(60, 30, 5, 2, 1),
    occupancy_cooldown=10,
    retry=5,
    stale=90,
)
# A decision engine answers in about a second. To save the energy of the
# inference, a calm scene backs off: 4 -> 8 -> 16 minutes at level 0 while active.
CADENCE_DECISION: Final = CadenceProfile(
    name="decision",
    active=(4, 2, 1, 1, 1),
    idle=(8, 4, 1, 1, 1),
    occupancy_cooldown=2,
    retry=2,
    stale=75,  # above the longest wait
    active_max=(16, 8, 1, 1, 1),
    idle_max=(60, 30, 1, 1, 1),
)
MAX_CALM_STEPS: Final = 8  # doublings counted, enough to reach any limit
# How often the text engine is called after a decision engine, by its own clock:
# never at level 0, at once when the risk rises. Only "active", "idle" and "retry" apply.
CADENCE_TEXTS: Final = CadenceProfile(
    name="texts",
    active=(15, 10, 5, 2, 1),
    idle=(60, 30, 5, 2, 1),
    occupancy_cooldown=10,
    retry=5,
    stale=90,
)
STARTUP_DELAY_S: Final = 30

# ------------------------------------------------------------------- engine
# The AI Task call is wrapped in a hard timeout: a backend that accepts the
# connection and never answers would otherwise block every later analysis.
ANALYSIS_TIMEOUT_S: Final = 180
TASK_NAME: Final = "Hazard analysis"

# Who scores the categories: one generative AI Task call or one decision action
# that answers a scored question per category.
ENGINE_AI_TASK: Final = "ai_task"
ENGINE_DECISION: Final = "decision"
# A level is taken when the probability of that level or a higher one reaches this.
DECISION_THRESHOLD: Final = 0.5

MAX_CUSTOM_PROMPT: Final = 20000  # characters

# ----------------------------------------------------------------- evidence
# Opt-in and private: outside the media folders and outside "www".
DEFAULT_SAVE_EVIDENCE: Final = False
DEFAULT_EVIDENCE_RETENTION: Final = 15  # days
MIN_EVIDENCE_RETENTION: Final = 1
MAX_EVIDENCE_RETENTION: Final = 365
EVIDENCE_FOLDER: Final = ("hazard_analysis", "evidence")  # inside the configuration folder
LEGACY_EVIDENCE_FOLDER: Final = "hazard_analysis"  # inside the local media folder: only pruned

STORAGE_VERSION: Final = 1
