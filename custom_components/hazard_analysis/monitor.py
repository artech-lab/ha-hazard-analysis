# SPDX-License-Identifier: GPL-3.0-or-later
"""Analysis engine for Hazard Analysis.

One ``HazardMonitor`` per config entry does the whole job:

    schedule -> camera images + sensors -> engines (timeout, fallback)
    -> validation -> hysteresis -> entities, alerts, evidence snapshots

It persists its state with ``Store`` so levels, texts and timestamps survive
a restart, and it never needs helpers, templates or automations.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Iterable
from dataclasses import replace
from datetime import datetime, timedelta
import logging
import math
from pathlib import Path
import re
import tempfile
import time
from typing import Any

from homeassistant.components import camera, persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util, slugify
import voluptuous as vol

from . import notify_text
from .analysis import (
    InvalidResponse,
    Reading,
    apply_hysteresis,
    cadence_minutes,
    level_name,
    next_calm,
    parse_decision,
    parse_reading,
    parse_scores,
    parse_texts,
    should_save_evidence,
    texts_due,
)
from .const import (
    ALERT_LEVEL,
    ANALYSIS_TIMEOUT_S,
    CADENCE_AI_TASK,
    CADENCE_DECISION,
    CONF_AI_TASK,
    CONF_AREA_DESCRIPTION,
    CONF_CAMERAS,
    CONF_CATEGORY_ENGINE,
    CONF_CUSTOM_PROMPT,
    CONF_DECISION_ACTION,
    CONF_DECISION_MODEL,
    CONF_ENV_SENSORS,
    CONF_EVIDENCE_PATH,
    CONF_EVIDENCE_RETENTION,
    CONF_FALLBACK_AI_TASK,
    CONF_NOTIFY,
    CONF_OCCUPANCY,
    CONF_SAVE_EVIDENCE,
    CONF_TEXT_AI_TASK,
    CONF_USE_CUSTOM_PROMPT,
    CONF_WORKDAY,
    DEFAULT_EVIDENCE_RETENTION,
    DEFAULT_SAVE_EVIDENCE,
    DOMAIN,
    ENGINE_AI_TASK,
    ENGINE_DECISION,
    EVIDENCE_FOLDER,
    HAZARDS,
    LEGACY_EVIDENCE_FOLDER,
    MAX_LEVEL,
    STARTUP_DELAY_S,
    STORAGE_VERSION,
    TASK_NAME,
    CadenceProfile,
)
from .prompt import (
    ALL_FIELDS,
    SCORE_FIELDS,
    TEXT_FIELDS,
    SensorReading,
    decision_state,
    instructions,
    language,
    questions,
    structure,
)

_LOGGER = logging.getLogger(__name__)

TICK = timedelta(minutes=1)

# Evidence file names. The current ones follow a prefix with the entry ID.
EVIDENCE_NAME = r"\d{8}-\d{6}-(?:high|critical)-camera\d+\.jpg"
LEGACY_EVIDENCE_NAME = r"\d{8}-\d{6}-(?:high|critical)-[a-z0-9_]+\.jpg"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _from_iso(value: Any) -> datetime | None:
    return dt_util.parse_datetime(str(value)) if value else None


def _legacy_folder_name(entry: ConfigEntry) -> str:
    return slugify(entry.title) or entry.entry_id


def default_evidence_dir(hass: HomeAssistant) -> Path:
    """Private default folder of the evidence snapshots."""
    return Path(hass.config.path(*EVIDENCE_FOLDER))


def public_dirs(hass: HomeAssistant) -> dict[str, list[str]]:
    """Folders where evidence is not allowed, by the error they cause."""
    return {
        "evidence_path_media": list(hass.config.media_dirs.values()),
        "evidence_path_www": [hass.config.path("www")],  # served on /local without login
    }


def check_evidence_dir(folder: str | Path, public: dict[str, list[str]], create: bool) -> str | None:
    """Translation key of what is wrong with a folder (blocking: run it in the executor)."""
    path = Path(folder)
    if not path.is_absolute():
        return "evidence_path_absolute"
    try:
        resolved = path.resolve()  # follows links and ".."
        for error, forbidden in public.items():
            if any(resolved.is_relative_to(Path(root).resolve()) for root in forbidden):
                return error
        if create:
            path.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=path):
                pass
    except (OSError, ValueError, RuntimeError):
        return "evidence_path_not_writable"
    return None


class HazardMonitor:
    """Analyses one area and keeps the latest result."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, version: str) -> None:
        """Initialise the monitor."""
        self.hass = hass
        self.entry = entry
        self.version = version
        conf = {**entry.data, **entry.options}

        self.cameras: list[str] = list(conf[CONF_CAMERAS])
        # Entries saved by an older version lack the newer keys: a missing one means its default.
        decision = conf.get(CONF_CATEGORY_ENGINE) == ENGINE_DECISION
        self.decision_action: str | None = (conf.get(CONF_DECISION_ACTION) or None) if decision else None
        self.decision_model: str = conf.get(CONF_DECISION_MODEL) or ""
        self.main_engine: str | None = None if decision else conf.get(CONF_AI_TASK)
        self.fallback_engine: str | None = conf.get(CONF_FALLBACK_AI_TASK) or None
        self.engines: list[str] = [engine for engine in (self.main_engine, self.fallback_engine) if engine]
        # Separate text engine; the one that scores the categories needs no second call.
        text_engine = conf.get(CONF_TEXT_AI_TASK) or None
        self.text_ai_task: str | None = text_engine if text_engine != self.main_engine else None
        self.rules: str | None = (conf.get(CONF_CUSTOM_PROMPT) or None) if conf.get(CONF_USE_CUSTOM_PROMPT) else None
        self.occupancy: str | None = conf.get(CONF_OCCUPANCY) or None
        self.workday: str | None = conf.get(CONF_WORKDAY) or None
        self.env_sensors: list[str] = list(conf.get(CONF_ENV_SENSORS) or [])
        self.area_description: str = conf.get(CONF_AREA_DESCRIPTION) or ""
        self.notify_services: list[str] = list(conf.get(CONF_NOTIFY) or [])
        self.save_evidence: bool = bool(conf.get(CONF_SAVE_EVIDENCE, DEFAULT_SAVE_EVIDENCE))
        self.evidence_days: int = int(conf.get(CONF_EVIDENCE_RETENTION, DEFAULT_EVIDENCE_RETENTION))
        self.evidence_dir = Path(conf.get(CONF_EVIDENCE_PATH) or default_evidence_dir(hass))
        self.used_evidence_dirs: set[str] = set()  # still pruned after the path changes

        # Latest result
        self.levels: dict[str, int | None] = dict.fromkeys(HAZARDS)
        self.confidence: int | None = None
        self.summary: str | None = None
        self.recommendation: str | None = None
        self.action_required: bool = False
        self.deescalation_pending = False
        self.last_analysis: datetime | None = None  # last successful analysis
        self.last_attempt: datetime | None = None
        self.last_error: str | None = None
        self.last_duration: float | None = None
        self.last_engine: str | None = None  # it assigned the levels
        self.category_engine: str | None = None  # kind of the last engine
        self.fell_back = False  # the last reading replaced a failed decision engine
        self.text_engine: str | None = None  # None: texts written by the integration
        self.text_error: str | None = None
        # Text engine after a decision engine: it has its own schedule.
        self.text_levels: dict[str, int] | None = None  # explained by the current AI texts
        self.text_asked: int | None = None  # highest level of the last call
        self.last_texts: datetime | None = None  # end of the last call
        self.probabilities: dict[str, list[float]] = {}
        self.alert_state = "clear"
        self.monitoring = True
        self.calm = 0  # analyses in a row with unchanged levels: they slow down the decision engine

        self.running = False
        self._lock = asyncio.Lock()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._task: asyncio.Task | None = None
        self._text_task: asyncio.Task | None = None
        self._text_target: dict[str, int] | None = None  # last decision, for the text engine
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")

    # ---------------------------------------------------------------- lifecycle

    @property
    def signal(self) -> str:
        """Dispatcher signal for this entry."""
        return f"{DOMAIN}_{self.entry.entry_id}"

    async def async_load(self) -> None:
        """Restore the last result."""
        data = await self._store.async_load() or {}
        levels = data.get("levels") or {}
        self.levels = {key: levels.get(key) for key in HAZARDS}
        self.confidence = data.get("confidence")
        self.summary = data.get("summary")
        self.recommendation = data.get("recommendation")
        self.action_required = bool(data.get("action_required", False))
        self.deescalation_pending = bool(data.get("deescalation_pending", False))
        self.last_analysis = _from_iso(data.get("last_analysis"))
        self.last_attempt = _from_iso(data.get("last_attempt"))
        self.last_error = data.get("last_error")
        self.last_duration = data.get("last_duration")
        self.last_engine = data.get("last_engine")
        # Readings stored before 1.2 came from a single AI Task call.
        self.category_engine = data.get("category_engine", ENGINE_AI_TASK if self.last_engine else None)
        self.fell_back = bool(data.get("fell_back", False))
        self.text_engine = data.get("text_engine", self.last_engine)
        self.text_error = data.get("text_error")
        self.text_levels = data.get("text_levels")
        self.text_asked = data.get("text_asked")
        self.last_texts = _from_iso(data.get("last_texts"))
        self.probabilities = dict(data.get("probabilities") or {})
        self.alert_state = data.get("alert_state", "clear")
        self.monitoring = bool(data.get("monitoring", True))
        self.calm = int(data.get("calm", 0))
        self.used_evidence_dirs = set(data.get("evidence_dirs") or [])

    @callback
    def async_start(self) -> None:
        """Start the schedule once Home Assistant is running."""
        self._unsubs.append(async_track_time_interval(self.hass, self._on_tick, TICK))
        self._unsubs.append(async_track_time_change(self.hass, self._on_prune, hour=3, minute=17, second=0))
        if self.occupancy:
            self._unsubs.append(async_track_state_change_event(self.hass, [self.occupancy], self._on_occupancy))
        self._unsubs.append(async_at_started(self.hass, self._on_started))

    @callback
    def _on_started(self, _hass: HomeAssistant) -> None:
        self._unsubs.append(async_call_later(self.hass, STARTUP_DELAY_S, self._on_tick))
        self._on_prune()

    async def async_stop(self) -> None:
        """Stop listening and save."""
        while self._unsubs:
            self._unsubs.pop()()
        for task in (self._task, self._text_task):
            if task and not task.done():
                task.cancel()
        await self._store.async_save(self._as_storage())

    # --------------------------------------------------------------- schedule

    @property
    def max_level(self) -> int:
        """Highest stored level."""
        return max((level for level in self.levels.values() if level is not None), default=0)

    @property
    def risk_level(self) -> str | None:
        """``none`` … ``critical``, ``None`` before the first analysis."""
        if all(level is None for level in self.levels.values()):
            return None
        return level_name(self.max_level)

    def is_active(self) -> bool:
        """Occupied or working hours; always active when neither is configured."""
        if not self.occupancy and not self.workday:
            return True
        return any(
            (state := self.hass.states.get(entity_id)) is not None and state.state == STATE_ON
            for entity_id in (self.occupancy, self.workday)
            if entity_id
        )

    @property
    def cadence(self) -> CadenceProfile:
        """Cadence of the engine in use.

        While the fallback AI Task entity stands in for the decision engine, its
        own slower cadence applies: it may be slow or paid for by the call.
        """
        return CADENCE_DECISION if self.decision_action and not self.fell_back else CADENCE_AI_TASK

    def next_due(self) -> datetime | None:
        """When the next periodic analysis is due (``None``: right away)."""
        if self.last_attempt is None:
            return None
        failed = self.last_error is not None
        minutes = cadence_minutes(self.max_level, self.is_active(), failed, self.cadence, self.calm)
        return self.last_attempt + timedelta(minutes=minutes)

    @property
    def stale(self) -> bool:
        """No successful analysis for too long while monitoring."""
        if not self.monitoring:
            return False
        if self.last_analysis is None:
            return self.last_error is not None
        return dt_util.utcnow() - self.last_analysis > timedelta(minutes=self.cadence.stale)

    @callback
    def _on_tick(self, _now: Any = None) -> None:
        if self.stale:
            self._notify()  # time alone turns the problem sensor on
        if not self.monitoring or self.running:
            return
        due = self.next_due()
        if due is None or dt_util.utcnow() >= due:
            self.schedule("periodic")

    @callback
    def _on_occupancy(self, event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        if not self.monitoring or self.running or new is None or new.state != STATE_ON:
            return
        cooldown = timedelta(minutes=self.cadence.occupancy_cooldown)
        self.calm = 0  # someone came in: back to the fastest schedule
        self._save()
        if self.last_attempt and dt_util.utcnow() - self.last_attempt < cooldown:
            return
        self.schedule("occupancy")

    @callback
    def schedule(self, reason: str) -> None:
        self._task = self.entry.async_create_background_task(
            self.hass, self.async_analyze(reason), f"{DOMAIN} analysis {self.entry.entry_id}"
        )

    async def async_set_monitoring(self, enabled: bool) -> None:
        """Pause or resume the automatic analyses."""
        self.monitoring = enabled
        self._save()
        self._notify()
        if enabled:
            self._on_tick()

    # --------------------------------------------------------------- analysis

    def _sensor_readings(self) -> list[SensorReading]:
        readings = []
        for entity_id in self.env_sensors:
            state = self.hass.states.get(entity_id)
            if state is None:
                continue
            readings.append(
                SensorReading(
                    name=state.attributes.get(ATTR_FRIENDLY_NAME) or entity_id,
                    value=state.state,
                    unit=state.attributes.get(ATTR_UNIT_OF_MEASUREMENT),
                    device_class=state.attributes.get(ATTR_DEVICE_CLASS),
                )
            )
        return readings

    def _camera_names(self) -> list[str]:
        names = []
        for entity_id in self.cameras:
            state = self.hass.states.get(entity_id)
            names.append(str(state.attributes.get(ATTR_FRIENDLY_NAME)) if state else entity_id)
        return names

    def _engine_order(self) -> list[str]:
        """Configured engines, unavailable ones last (still tried if nothing else is left)."""

        def unavailable(entity_id: str) -> bool:
            state = self.hass.states.get(entity_id)
            return state is None or state.state == STATE_UNAVAILABLE

        return sorted(self.engines, key=unavailable)

    async def _async_generate(
        self, engine: str, fields: tuple[str, ...] = ALL_FIELDS, levels: dict[str, int] | None = None
    ) -> Any:
        """Run one AI Task call with a hard timeout and return its ``data``."""
        prompt = instructions(
            self._camera_names(),
            self._sensor_readings(),
            self.hass.config.language,
            self.area_description,
            rules=self.rules,
            fields=fields,
            levels=levels,
        )
        async with asyncio.timeout(ANALYSIS_TIMEOUT_S):
            response = await self.hass.services.async_call(
                "ai_task",
                "generate_data",
                {
                    "task_name": TASK_NAME,
                    "entity_id": engine,
                    "instructions": prompt,
                    "structure": structure(fields),
                    "attachments": [
                        {"media_content_id": f"media-source://camera/{entity_id}", "media_content_type": "image/jpeg"}
                        for entity_id in self.cameras
                    ],
                },
                blocking=True,
                return_response=True,
            )
        return (response or {}).get("data")

    async def _async_decide(self, action: str) -> Reading:
        """Ask the decision engine one scored question per category."""
        data: dict[str, Any] = {
            "questions": questions(),
            "images": list(self.cameras),  # same order as the views listed in "state"
            "state": decision_state(
                self._camera_names(), self._sensor_readings(), self.area_description, rules=self.rules
            ),
        }
        if self.decision_model:
            data["model"] = self.decision_model
        domain, _, service = action.partition(".")
        async with asyncio.timeout(ANALYSIS_TIMEOUT_S):
            response = await self.hass.services.async_call(domain, service, data, blocking=True, return_response=True)
        return parse_decision(response)

    async def _async_read(self, engine: str) -> Reading:
        """Levels and texts, or only the levels when another engine writes the texts."""
        if self._needs_texts(engine):
            return parse_scores(await self._async_generate(engine, SCORE_FIELDS))
        return parse_reading(await self._async_generate(engine), language(self.hass.config.language)[1])

    async def _async_texts(self, engine: str, levels: dict[str, int]) -> dict[str, Any]:
        data = await self._async_generate(engine, TEXT_FIELDS, levels)
        return parse_texts(data, language(self.hass.config.language)[1])

    def _needs_texts(self, engine: str) -> bool:
        """Whether the levels of this engine come without texts."""
        return engine == self.decision_action or (self.text_ai_task is not None and engine == self.main_engine)

    async def _async_try[T](self, what: str, engine: str, call: Awaitable[T], errors: list[str]) -> T | None:
        """Result of an engine call, or ``None`` after recording and logging its error."""
        try:
            return await call
        except TimeoutError:
            errors.append(f"{engine}: no answer within {ANALYSIS_TIMEOUT_S} s")
        except InvalidResponse as err:
            errors.append(f"{engine}: invalid response (field '{err}')")
        except (HomeAssistantError, vol.Invalid, ValueError, KeyError) as err:
            errors.append(f"{engine}: {err}")
        except Exception as err:  # whatever a third-party action raises, the next engine must still run
            errors.append(f"{engine}: {type(err).__name__} {err}")
        _LOGGER.warning("Hazard analysis (%s) failed: %s", what, errors[-1])
        return None

    async def _async_scores(self, reason: str, errors: list[str]) -> tuple[Reading, str] | None:
        """Reading and name of the first engine that answers."""
        if action := self.decision_action:
            reading = await self._async_try(reason, action, self._async_decide(action), errors)
            if reading is not None:
                return reading, action
        for engine in self._engine_order():
            reading = await self._async_try(reason, engine, self._async_read(engine), errors)
            if reading is not None:
                return reading, engine
        return None

    async def _async_ask_texts(self, levels: dict[str, int], errors: list[str]) -> tuple[dict[str, Any], str] | None:
        """Texts and name of the first text engine that answers."""
        for engine in dict.fromkeys(filter(None, (self.text_ai_task, self.fallback_engine))):
            texts = await self._async_try("texts", engine, self._async_texts(engine, levels), errors)
            if texts is not None:
                return texts, engine
        return None

    def _standard_texts(self, reading: Reading) -> Reading:
        return replace(reading, **notify_text.report(self.hass.config.language, reading.levels))

    async def _async_add_texts(self, reading: Reading, errors: list[str]) -> tuple[Reading, str | None]:
        """Complete a reading that has only the levels, with the engine that wrote the texts; never fails."""
        if self.text_ai_task and (result := await self._async_ask_texts(reading.levels, errors)) is not None:
            return replace(reading, **result[0]), result[1]
        return self._standard_texts(reading), None

    # ---------------------------------------- texts after a decision engine

    def _interim_texts(self, reading: Reading) -> tuple[Reading, str | None]:
        """Texts of a decision that does not wait for the text engine.

        The AI texts stay while they explain the same levels; otherwise, and
        always when every level is 0, the integration writes standard ones.
        """
        if reading.max_level and self.text_engine and reading.levels == self.text_levels:
            kept = replace(
                reading,
                summary=self.summary or "",
                recommendation=self.recommendation or "",
                action_required=self.action_required,
            )
            return kept, self.text_engine
        return self._standard_texts(reading), None

    def _texts_due(self) -> bool:
        if self._text_target is None:
            return False
        elapsed = (dt_util.utcnow() - self.last_texts).total_seconds() / 60 if self.last_texts else math.inf
        level = max(self._text_target.values())
        failed = self.text_error is not None and self.text_engine is None  # not even the fallback answered
        return texts_due(level, self.text_asked, elapsed, self.is_active(), failed)

    @callback
    def _start_texts(self, force: bool) -> None:
        """Call the text engine in the background, if it is time to."""
        if self._text_target is None or (self._text_task and not self._text_task.done()):
            return
        if self._texts_due() or (force and any(self._text_target.values())):
            self._text_task = self.entry.async_create_background_task(
                self.hass, self._async_update_texts(self._text_target), f"{DOMAIN} texts {self.entry.entry_id}"
            )

    async def _async_update_texts(self, levels: dict[str, int]) -> None:
        while True:
            errors: list[str] = []
            result = await self._async_ask_texts(levels, errors)
            self.text_asked = max(levels.values())
            self.last_texts = dt_util.utcnow()
            self.text_error = "; ".join(errors) or None
            # The scene may have changed in the meantime: texts about other levels are dropped.
            if result is not None and levels == self._text_target:
                texts, self.text_engine = result
                self.text_levels = dict(levels)
                self.summary = texts["summary"]
                self.recommendation = texts["recommendation"]
                self.action_required = texts["action_required"]
            self._save()
            self._notify()
            if self._text_target is None or not self._texts_due():
                return
            levels = self._text_target  # the risk rose during the call

    async def async_analyze(self, reason: str = "manual") -> bool:
        """Run one analysis. Returns ``True`` on success; never raises."""
        if self._lock.locked():
            return False
        async with self._lock:
            self.running = True
            self._notify()
            started = time.monotonic()
            errors: list[str] = []
            text_errors: list[str] = []
            result: tuple[Reading, str] | None = None
            try:
                result = await self._async_scores(reason, errors)
                if result is not None:
                    reading, engine = result
                    text_engine: str | None = engine
                    texts_later = self.text_ai_task is not None and engine == self.decision_action
                    if self._needs_texts(engine) and not texts_later:
                        reading, text_engine = await self._async_add_texts(reading, text_errors)
            finally:
                self.running = False
                self.last_attempt = dt_util.utcnow()
                self.last_duration = round(time.monotonic() - started, 1)

            if result is None:
                self.last_error = "; ".join(errors) or "no AI Task entity configured"
                self._save()
                self._notify()
                return False

            self.last_error = None
            self.last_engine = engine
            self.category_engine = ENGINE_DECISION if engine == self.decision_action else ENGINE_AI_TASK
            self.fell_back = self.decision_action is not None and engine != self.decision_action
            if texts_later:
                # The levels do not wait for the text engine, which follows its own schedule.
                self._text_target = dict(reading.levels)
                reading, text_engine = self._interim_texts(reading)
                if not reading.max_level:
                    self.text_error = None
            else:
                self._text_target = None
                self.text_error = "; ".join(text_errors) or None
                if text_engine:
                    self.text_levels = dict(reading.levels)
                    self.text_asked = reading.max_level
                    self.last_texts = self.last_attempt
            self.text_engine = text_engine
            self.probabilities = reading.probabilities
            await self._async_apply(reading)
            if texts_later:
                self._start_texts(force=reason == "manual")
            return True

    async def _async_apply(self, reading: Reading) -> None:
        previous_max = self.max_level
        previous = dict(self.levels)
        write, self.deescalation_pending = apply_hysteresis(self.max_level, reading, self.deescalation_pending)
        if write:
            self.levels = dict(reading.levels)
        self.calm = next_calm(self.calm, previous, self.levels, self.deescalation_pending)
        self.confidence = reading.confidence
        self.summary = reading.summary
        self.recommendation = reading.recommendation
        self.action_required = reading.action_required
        self.last_analysis = self.last_attempt
        self._save()
        self._notify()

        if self.save_evidence and should_save_evidence(previous_max, self.max_level):
            await self._async_save_evidence(self.max_level)
        await self._async_alert()

    # ----------------------------------------------------------------- alerts

    async def _async_alert(self) -> None:
        """Notify on transitions between clear, high and critical."""
        level = self.max_level
        state = "critical" if level >= MAX_LEVEL else "high" if level >= ALERT_LEVEL else "clear"
        if state == self.alert_state:
            return
        previous, self.alert_state = self.alert_state, state
        self._save()

        lang = self.hass.config.language
        name = self.entry.title
        notification_id = f"{DOMAIN}_{self.entry.entry_id}"
        if state == "clear":
            title = notify_text.text(lang, "clear_title", name=name)
            message = self.summary or notify_text.text(lang, "clear_message")
            persistent_notification.async_dismiss(self.hass, notification_id)
            if previous == "clear":
                return
        else:
            title = notify_text.text(lang, f"{state}_title", name=name)
            worst = [notify_text.text(lang, key) for key, value in self.levels.items() if value == level]
            message = f"[{', '.join(worst)}] {self.summary or ''}".strip()
            if self.action_required and self.recommendation:
                message += "\n" + notify_text.text(lang, "action", text=self.recommendation)
            persistent_notification.async_create(self.hass, message, title, notification_id)

        for service in self.notify_services:
            data: dict[str, Any] = {"tag": notification_id}
            if state != "clear" and self.cameras:
                data["image"] = f"/api/camera_proxy/{self.cameras[0]}"
            if state == "critical":
                data |= {"priority": "high", "ttl": 0, "push": {"interruption-level": "time-sensitive"}}
            try:
                await self.hass.services.async_call(
                    "notify", service.removeprefix("notify."), {"title": title, "message": message, "data": data}
                )
            except (HomeAssistantError, ValueError) as err:
                _LOGGER.warning("Hazard alert via notify.%s failed: %s", service, err)

    # --------------------------------------------------------------- evidence

    @property
    def _evidence_prefix(self) -> str:
        return f"{DOMAIN}-{self.entry.entry_id}-"

    async def _async_save_evidence(self, level: int) -> None:
        stamp = dt_util.now().strftime("%Y%m%d-%H%M%S")
        if str(self.evidence_dir) not in self.used_evidence_dirs:
            self.used_evidence_dirs.add(str(self.evidence_dir))
            self._save()
        for number, entity_id in enumerate(self.cameras, 1):
            try:
                image = await camera.async_get_image(self.hass, entity_id)
            except HomeAssistantError as err:
                _LOGGER.warning("Evidence snapshot of %s failed: %s", entity_id, err)
                continue
            # Generated name only: nothing typed by the user ends up in it.
            path = self.evidence_dir / f"{self._evidence_prefix}{stamp}-{level_name(level)}-camera{number}.jpg"
            error = await self.hass.async_add_executor_job(_write_evidence, path, image.content, public_dirs(self.hass))
            if error:
                _LOGGER.warning("Evidence snapshot of %s not saved: %s", entity_id, error)

    @callback
    def _on_prune(self, _now: datetime | None = None) -> None:
        """Delete expired snapshots, also when saving is disabled."""
        folders = {default_evidence_dir(self.hass), self.evidence_dir, *map(Path, self.used_evidence_dirs)}
        # Old media folder: every subfolder except the ones that other entries prune.
        entries = self.hass.config_entries.async_entries(DOMAIN)
        others = {_legacy_folder_name(entry) for entry in entries} - {_legacy_folder_name(self.entry)}
        media = self.hass.config.media_dirs.get("local") or self.hass.config.path("media")
        self.hass.async_add_executor_job(
            _prune_all,
            folders,
            re.compile(re.escape(self._evidence_prefix) + EVIDENCE_NAME),
            Path(media) / LEGACY_EVIDENCE_FOLDER,
            others,
            self.evidence_days,
        )

    # ---------------------------------------------------------------- storage

    def _as_storage(self) -> dict[str, Any]:
        return {
            "levels": self.levels,
            "confidence": self.confidence,
            "summary": self.summary,
            "recommendation": self.recommendation,
            "action_required": self.action_required,
            "deescalation_pending": self.deescalation_pending,
            "last_analysis": _iso(self.last_analysis),
            "last_attempt": _iso(self.last_attempt),
            "last_error": self.last_error,
            "last_duration": self.last_duration,
            "last_engine": self.last_engine,
            "category_engine": self.category_engine,
            "fell_back": self.fell_back,
            "text_engine": self.text_engine,
            "text_error": self.text_error,
            "text_levels": self.text_levels,
            "text_asked": self.text_asked,
            "last_texts": _iso(self.last_texts),
            "probabilities": self.probabilities,
            "alert_state": self.alert_state,
            "monitoring": self.monitoring,
            "calm": self.calm,
            "evidence_dirs": sorted(self.used_evidence_dirs),
        }

    def diagnostics(self) -> dict[str, Any]:
        """State for the diagnostics download (no images, paths or texts of the scene)."""
        data = self._as_storage()
        data.pop("summary")
        data.pop("recommendation")
        data.pop("evidence_dirs")
        return {
            **data,
            "version": self.version,
            "running": self.running,
            "active": self.is_active(),
            "cadence_profile": self.cadence.name,
            "next_due": _iso(self.next_due()),
            "cameras": len(self.cameras),
            "engines": len(self.engines),
            "environment_sensors": len(self.env_sensors),
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._as_storage, 5)

    @callback
    def _notify(self) -> None:
        async_dispatcher_send(self.hass, self.signal)


def _write_evidence(path: Path, content: bytes, public: dict[str, list[str]]) -> str | None:
    """Write a snapshot; return the error instead of raising, so the alert is never lost."""
    # Checked again at every write: media folders and links can change after the setup.
    if error := check_evidence_dir(path.parent, public, create=True):
        return error
    try:
        path.write_bytes(content)
    except OSError as err:
        return str(err)
    return None


def _prune_all(
    folders: Iterable[Path], name: re.Pattern[str], legacy_root: Path, legacy_skip: set[str], days: int
) -> None:
    for folder in folders:
        _prune(folder, name, days)
    try:
        legacy = [path for path in legacy_root.iterdir() if path.name not in legacy_skip and not path.is_symlink()]
    except OSError:
        return  # never created
    for folder in legacy:
        _prune(folder, re.compile(LEGACY_EVIDENCE_NAME), days)


def _prune(folder: Path, name: re.Pattern[str], days: int) -> None:
    """Delete the files of the integration older than the limit, and nothing else."""
    limit = time.time() - days * 86400
    try:
        files = [path for path in folder.iterdir() if name.fullmatch(path.name)] if folder.is_dir() else []
    except OSError as err:
        _LOGGER.warning("Evidence cleanup failed: %s", err)
        return
    for file in files:
        try:
            if file.is_file() and file.stat().st_mtime < limit:
                file.unlink(missing_ok=True)
        except OSError as err:
            _LOGGER.warning("Evidence cleanup failed: %s", err)
