"""The monitor on a real Home Assistant core: fake AI answers in, entities and alerts out."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import time
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.components.camera import Image
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.template import Template
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

from custom_components.hazard_analysis.const import CONFIG_VERSION, DOMAIN
from custom_components.hazard_analysis.diagnostics import async_get_config_entry_diagnostics
from custom_components.hazard_analysis.monitor import HazardMonitor
from custom_components.hazard_analysis.prompt import SCORE_FIELDS, TEXT_FIELDS, questions

from .common import CAMERAS, DECISION, ENGINE, FALLBACK, SAFE, add_engines, decision, reading

P = "hazard_monitor"


class FakeAI:
    """Replaces the ``ai_task.generate_data`` service."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.answers: dict[str, Any] = {ENGINE: SAFE}
        self.calls: list[dict[str, Any]] = []
        hass.services.async_register("ai_task", "generate_data", self._handle, supports_response=SupportsResponse.ONLY)

    async def _handle(self, call: ServiceCall) -> dict[str, Any]:
        self.calls.append(dict(call.data))
        answer = self.answers[call.data["entity_id"]]
        if answer == "hang":
            await asyncio.sleep(3600)
        if isinstance(answer, Exception):
            raise answer
        return {"conversation_id": "x", "data": answer}


@pytest.fixture
async def ai(hass: HomeAssistant) -> FakeAI:
    add_engines(hass, ENGINE, FALLBACK)
    assert await async_setup_component(hass, "ai_task", {})  # then override its service
    return FakeAI(hass)


async def _setup(hass: HomeAssistant, **options: Any) -> HazardMonitor:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hazard monitor",
        data={"cameras": CAMERAS, "ai_task_entity": ENGINE},
        options=options,
        version=CONFIG_VERSION,
    )
    entry.add_to_hass(hass)
    with patch.object(HazardMonitor, "async_start"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry.runtime_data


@pytest.fixture
def dirs(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Temporary configuration folder, with the media folder inside."""
    hass.config.config_dir = str(tmp_path)
    hass.config.media_dirs = {"local": str(tmp_path / "media")}
    return tmp_path


def _old_file(path: Path, days: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"jpeg")
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))
    return path


async def _analyze_critical(hass: HomeAssistant, ai: FakeAI, monitor: HazardMonitor) -> AsyncMock:
    ai.answers[ENGINE] = reading(smoke=4)
    get_image = AsyncMock(return_value=Image("image/jpeg", b"jpeg"))
    with patch("homeassistant.components.camera.async_get_image", get_image):
        await monitor.async_analyze()
        await hass.async_block_till_done()
    return get_image


def _state(hass: HomeAssistant, entity_id: str) -> str:
    return hass.states.get(entity_id).state


async def test_first_analysis_fills_every_entity(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass)
    assert _state(hass, f"sensor.{P}_risk_level") == "unknown"

    assert await monitor.async_analyze()
    await hass.async_block_till_done()

    call = ai.calls[0]
    assert call["entity_id"] == ENGINE
    assert [a["media_content_id"] for a in call["attachments"]] == [f"media-source://camera/{c}" for c in CAMERAS]
    assert "minimum" not in str(call["structure"])  # some providers reject min/max
    assert _state(hass, f"sensor.{P}_risk_level") == "none"
    assert _state(hass, f"sensor.{P}_fire") == "0"
    assert _state(hass, f"sensor.{P}_confidence") == "9"
    assert _state(hass, f"sensor.{P}_summary") == "The area looks clear."
    reco = hass.states.get(f"sensor.{P}_recommendation")
    assert reco.state == "No action needed" and reco.attributes["action_required"] is False
    assert _state(hass, f"binary_sensor.{P}_hazard") == "off"
    assert _state(hass, f"binary_sensor.{P}_problem") == "off"
    assert _state(hass, f"sensor.{P}_last_analysis") != "unknown"


async def test_escalate_at_once_deescalate_after_two_readings(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass, save_evidence=False)
    ai.answers[ENGINE] = reading(fire=3, recommendation="Switch off the soldering iron")
    await monitor.async_analyze()
    await hass.async_block_till_done()
    assert _state(hass, f"sensor.{P}_risk_level") == "high"
    assert _state(hass, f"binary_sensor.{P}_hazard") == "on"

    ai.answers[ENGINE] = SAFE
    await monitor.async_analyze()
    await hass.async_block_till_done()
    assert _state(hass, f"sensor.{P}_fire") == "3"  # kept
    assert _state(hass, f"binary_sensor.{P}_deescalation_pending") == "on"
    assert _state(hass, f"sensor.{P}_summary") == "The area looks clear."  # texts always written

    await monitor.async_analyze()
    await hass.async_block_till_done()
    assert _state(hass, f"sensor.{P}_fire") == "0"
    assert _state(hass, f"binary_sensor.{P}_deescalation_pending") == "off"


async def test_invalid_response_keeps_values(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass)
    await monitor.async_analyze()
    ai.answers[ENGINE] = {"fire": "lots", "summary": "?"}
    ai.answers[FALLBACK] = {"summary": "incomplete"}
    assert not await monitor.async_analyze()
    await hass.async_block_till_done()
    assert _state(hass, f"sensor.{P}_summary") == "The area looks clear."
    problem = hass.states.get(f"binary_sensor.{P}_problem")
    assert problem.state == "on"
    assert "invalid response" in problem.attributes["last_error"]


async def test_hanging_engine_falls_back(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass, fallback_ai_task_entity=FALLBACK)
    ai.answers[ENGINE] = "hang"
    ai.answers[FALLBACK] = reading(other=1)
    with patch("custom_components.hazard_analysis.monitor.ANALYSIS_TIMEOUT_S", 0.05):
        assert await monitor.async_analyze()
    await hass.async_block_till_done()
    assert _state(hass, f"sensor.{P}_other") == "1"
    assert monitor.last_engine == FALLBACK


async def test_unavailable_engine_is_tried_last(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass, fallback_ai_task_entity=FALLBACK)
    hass.states.async_set(ENGINE, "unavailable")
    ai.answers[FALLBACK] = SAFE
    await monitor.async_analyze()
    assert [call["entity_id"] for call in ai.calls] == [FALLBACK]


async def test_alerts_and_evidence(hass: HomeAssistant, ai: FakeAI, dirs: Path) -> None:
    pushes = async_mock_service(hass, "notify", "mobile_app_phone")
    monitor = await _setup(hass, notify_services=["mobile_app_phone"], save_evidence=True)
    ai.answers[ENGINE] = reading(smoke=4, summary="Dense smoke near the bench", recommendation="Leave the room")
    image = Image("image/jpeg", b"jpeg")
    with patch("homeassistant.components.camera.async_get_image", AsyncMock(return_value=image)):
        await monitor.async_analyze()
        await hass.async_block_till_done()

    assert len(pushes) == 1
    assert pushes[0].data["title"].startswith("🚨")
    assert "Leave the room" in pushes[0].data["message"]
    assert pushes[0].data["data"]["image"] == f"/api/camera_proxy/{CAMERAS[0]}"
    files = sorted((dirs / "hazard_analysis" / "evidence").iterdir())
    assert files == sorted(dirs.rglob("*.jpg"))  # nowhere else
    assert len(files) == 2 and all("-critical-camera" in path.name for path in files)

    ai.answers[ENGINE] = SAFE
    await monitor.async_analyze()
    await monitor.async_analyze()
    await hass.async_block_till_done()
    assert len(pushes) == 2
    assert pushes[1].data["title"].startswith("✅")


@pytest.mark.parametrize("options", [{}, {"save_evidence": False}])
async def test_no_evidence_unless_enabled(hass: HomeAssistant, ai: FakeAI, dirs: Path, options: dict[str, Any]) -> None:
    monitor = await _setup(hass, **options)
    assert monitor.save_evidence is False
    get_image = await _analyze_critical(hass, ai, monitor)
    monitor._on_prune()
    await hass.async_block_till_done(wait_background_tasks=True)
    get_image.assert_not_called()
    assert monitor.alert_state == "critical"
    assert not (dirs / "hazard_analysis").exists()
    assert not (dirs / "media").exists()
    assert not list(dirs.rglob("*.jpg"))


async def test_evidence_custom_path(hass: HomeAssistant, ai: FakeAI, dirs: Path) -> None:
    folder = dirs / "private"
    monitor = await _setup(hass, save_evidence=True, evidence_path=str(folder))
    await _analyze_critical(hass, ai, monitor)
    assert len(list(folder.iterdir())) == 2
    assert str(folder) not in str(monitor.diagnostics())

    # The folder is still pruned after the path changes.
    entry = monitor.entry
    with patch.object(HazardMonitor, "async_start"):
        hass.config_entries.async_update_entry(entry, options={"save_evidence": False})
        await hass.async_block_till_done()
    assert entry.runtime_data is not monitor
    for path in folder.iterdir():
        _old_file(path, 16)
    entry.runtime_data._on_prune()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("public", ["media", "www"])
async def test_evidence_never_in_public_folders(hass: HomeAssistant, ai: FakeAI, dirs: Path, public: str) -> None:
    monitor = await _setup(hass, save_evidence=True, evidence_path=str(dirs / public / "x"))
    await _analyze_critical(hass, ai, monitor)
    assert not (dirs / public).exists()
    assert monitor.alert_state == "critical"


async def test_evidence_write_error_does_not_stop_the_alert(hass: HomeAssistant, ai: FakeAI, dirs: Path) -> None:
    monitor = await _setup(hass, save_evidence=True)
    with patch.object(Path, "write_bytes", side_effect=OSError("disk full")):
        await _analyze_critical(hass, ai, monitor)
    assert monitor.alert_state == "critical"


@pytest.mark.parametrize("save", [True, False])
async def test_prune_by_age_only_own_files(hass: HomeAssistant, ai: FakeAI, dirs: Path, save: bool) -> None:
    monitor = await _setup(hass, save_evidence=save, evidence_retention_days=5)
    other = MockConfigEntry(domain=DOMAIN, title="Other area", version=CONFIG_VERSION)
    other.add_to_hass(hass)
    folder = dirs / "hazard_analysis" / "evidence"
    media = dirs / "media" / "hazard_analysis"
    name = "20260101-120000-high-camera1.jpg"
    own = f"hazard_analysis-{monitor.entry.entry_id}-{name}"
    legacy = "20260101-120000-critical-area_north.jpg"
    expired = [
        _old_file(folder / own, 6),
        _old_file(media / P / legacy, 6),
        _old_file(media / "former_title" / legacy, 6),
    ]
    kept = [
        _old_file(folder / own.replace("camera1", "camera2"), 4),
        _old_file(folder / f"hazard_analysis-{other.entry_id}-{name}", 6),
        _old_file(folder / "holiday.jpg", 99),
        _old_file(folder / "sub" / own, 99),
        _old_file(media / P / legacy.replace("north", "south"), 4),
        _old_file(media / P / "holiday.jpg", 99),
        _old_file(media / "other_area" / legacy, 6),
        _old_file(media.parent / legacy, 99),
    ]
    monitor._on_prune()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not any(path.exists() for path in expired)
    assert all(path.exists() for path in kept)


async def test_prune_at_startup_and_daily(hass: HomeAssistant, ai: FakeAI, dirs: Path, freezer) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hazard monitor",
        data={"cameras": CAMERAS, "ai_task_entity": ENGINE},
        version=CONFIG_VERSION,
    )
    entry.add_to_hass(hass)
    name = f"hazard_analysis-{entry.entry_id}-20260101-120000-high-camera1.jpg"
    path = _old_file(dirs / "hazard_analysis" / "evidence" / name, 16)  # default: 15 days
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not path.exists()

    _old_file(path, 16)
    now = dt_util.now()
    due = now.replace(hour=3, minute=17, second=0, microsecond=0)
    if due <= now:
        due += timedelta(days=1)
    freezer.move_to(due)
    async_fire_time_changed(hass, due)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not path.exists()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("options", "expected"),
    [({}, False), ({"save_evidence": True}, True), ({"save_evidence": False}, False), ({"notify_services": []}, False)],
)
async def test_migration(hass: HomeAssistant, ai: FakeAI, dirs: Path, options: dict[str, Any], expected: bool) -> None:
    media_file = _old_file(dirs / "media" / "hazard_analysis" / P / "20260101-120000-high-area_north.jpg", 1)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hazard monitor",
        data={"cameras": CAMERAS, "ai_task_entity": ENGINE},
        options=options,
        version=1,
    )
    entry.add_to_hass(hass)
    with patch.object(HazardMonitor, "async_start"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.version == CONFIG_VERSION
    assert entry.options == {**options, "save_evidence": expected}
    assert entry.runtime_data.save_evidence is expected
    entry.runtime_data._on_prune()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert media_file.exists()  # neither moved nor deleted before it expires


async def test_newer_entry_is_refused(hass: HomeAssistant, ai: FakeAI) -> None:
    entry = MockConfigEntry(domain=DOMAIN, version=CONFIG_VERSION + 1)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)


async def test_schedule(hass: HomeAssistant, ai: FakeAI) -> None:
    hass.states.async_set("binary_sensor.area_occupancy", "off")
    monitor = await _setup(hass, occupancy_entity="binary_sensor.area_occupancy")
    assert monitor.next_due() is None
    await monitor.async_analyze()
    assert monitor.next_due() - monitor.last_attempt == timedelta(minutes=60)  # idle, nothing found
    hass.states.async_set("binary_sensor.area_occupancy", "on")
    assert monitor.next_due() - monitor.last_attempt == timedelta(minutes=15)

    ai.answers[ENGINE] = reading(flood=2)
    await monitor.async_analyze()
    assert monitor.next_due() - monitor.last_attempt == timedelta(minutes=5)

    ai.answers[ENGINE] = {}
    await monitor.async_analyze()
    assert monitor.next_due() - monitor.last_attempt == timedelta(minutes=5)  # retry


async def test_tick_respects_monitoring_switch(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass)
    await hass.services.async_call("switch", "turn_off", {"entity_id": f"switch.{P}_monitoring"}, blocking=True)
    monitor._on_tick()
    await hass.async_block_till_done()
    assert ai.calls == []

    await hass.services.async_call("switch", "turn_on", {"entity_id": f"switch.{P}_monitoring"}, blocking=True)
    await hass.async_block_till_done()
    assert len(ai.calls) == 1

    monitor.last_attempt = dt_util.utcnow() - timedelta(minutes=5)
    monitor._on_tick()
    await hass.async_block_till_done()
    assert len(ai.calls) == 1  # not due yet (15 min)


async def test_button_and_restore(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass, save_evidence=False)
    ai.answers[ENGINE] = reading(accident=2)
    await hass.services.async_call("button", "press", {"entity_id": f"button.{P}_analyze_now"}, blocking=True)
    await hass.async_block_till_done()
    assert _state(hass, f"sensor.{P}_accident") == "2"

    entry = monitor.entry
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, f"sensor.{P}_accident") == "2"
    assert _state(hass, f"sensor.{P}_risk_level") == "medium"


async def test_start_runs_first_analysis_then_unloads(hass: HomeAssistant, ai: FakeAI, freezer) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="Hazard monitor", data={"cameras": CAMERAS, "ai_task_entity": ENGINE})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert ai.calls == []

    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(ai.calls) == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(minutes=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(ai.calls) == 1


# --------------------------------------------------- separate text engine

TEXT = "ai_task.writer"
SNAPSHOTS = Path(__file__).parent / "snapshots"


async def _analyze(hass: HomeAssistant, monitor: HazardMonitor) -> bool:
    result = await monitor.async_analyze()
    await hass.async_block_till_done()
    return result


async def test_default_payload_is_frozen(hass: HomeAssistant, ai: FakeAI) -> None:
    """Without the new options: the single call of version 1.1, byte for byte."""
    monitor = await _setup(hass)
    for camera_id, name in zip(CAMERAS, ("North view", "South view"), strict=True):
        hass.states.async_set(camera_id, "idle", {"friendly_name": name})
    hass.states.async_set(
        "sensor.workshop_pm10",
        "31",
        {"friendly_name": "Workshop PM10", "unit_of_measurement": "µg/m³", "device_class": "pm10"},
    )
    hass.states.async_set(
        "binary_sensor.workshop_leak", "off", {"friendly_name": "Workshop leak", "device_class": "moisture"}
    )
    hass.states.async_set("sensor.door", "unavailable", {"friendly_name": "Door"})
    monitor.env_sensors = ["sensor.workshop_pm10", "binary_sensor.workshop_leak", "sensor.door"]
    monitor.area_description = " electronics lab "
    hass.config.language = "it-IT"
    assert await _analyze(hass, monitor)
    assert ai.calls == [
        {
            "task_name": "Hazard analysis",
            "entity_id": ENGINE,
            "instructions": (SNAPSHOTS / "instructions_full.txt").read_text(encoding="utf-8"),
            "structure": json.loads((SNAPSHOTS / "structure.json").read_text(encoding="utf-8")),
            "attachments": [
                {"media_content_id": f"media-source://camera/{c}", "media_content_type": "image/jpeg"} for c in CAMERAS
            ],
        }
    ]
    risk = hass.states.get(f"sensor.{P}_risk_level")
    assert risk.attributes["category_engine"] == "ai_task"
    assert "probabilities" not in hass.states.get(f"sensor.{P}_fire").attributes
    assert monitor.text_engine == ENGINE and monitor.text_error is None


async def test_text_engine(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass, text_ai_task_entity=TEXT)
    ai.answers[ENGINE] = {key: reading(fire=3)[key] for key in SCORE_FIELDS}
    ai.answers[TEXT] = {"summary": "Flames on the bench.", "recommendation": "Cut the power"}
    assert await _analyze(hass, monitor)

    assert [call["entity_id"] for call in ai.calls] == [ENGINE, TEXT]
    assert tuple(ai.calls[0]["structure"]) == SCORE_FIELDS
    assert tuple(ai.calls[1]["structure"]) == TEXT_FIELDS
    assert "- **fire**: 3 (high)" in ai.calls[1]["instructions"]
    assert ai.calls[0]["attachments"] == ai.calls[1]["attachments"]
    assert _state(hass, f"sensor.{P}_fire") == "3"
    assert _state(hass, f"sensor.{P}_summary") == "Flames on the bench."
    assert (monitor.last_engine, monitor.text_engine) == (ENGINE, TEXT)

    # The text call explains the new reading, not the level still held by the hysteresis.
    ai.answers[ENGINE] = {key: SAFE[key] for key in SCORE_FIELDS}
    await _analyze(hass, monitor)
    assert "- **fire**: 0 (none)" in ai.calls[3]["instructions"]
    assert _state(hass, f"sensor.{P}_fire") == "3"


async def test_text_engine_equal_to_the_main_one(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass, text_ai_task_entity=ENGINE)
    assert await _analyze(hass, monitor)
    assert len(ai.calls) == 1 and "summary" in ai.calls[0]["structure"]


async def test_fallback_answers_in_one_call(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass, text_ai_task_entity=TEXT, fallback_ai_task_entity=FALLBACK)
    ai.answers |= {ENGINE: HomeAssistantError("down"), FALLBACK: reading(other=1, summary="From the fallback.")}
    assert await _analyze(hass, monitor)
    assert [call["entity_id"] for call in ai.calls] == [ENGINE, FALLBACK]
    assert _state(hass, f"sensor.{P}_summary") == "From the fallback."
    assert monitor.text_engine == FALLBACK


@pytest.mark.parametrize("failure", ["hang", HomeAssistantError("down"), RuntimeError("bug"), {"summary": "Half"}])
async def test_text_failure_keeps_the_levels(
    hass: HomeAssistant, ai: FakeAI, caplog: pytest.LogCaptureFixture, failure: Any
) -> None:
    monitor = await _setup(hass, text_ai_task_entity=TEXT, fallback_ai_task_entity=FALLBACK)
    ai.answers |= {ENGINE: reading(flood=2), TEXT: failure, FALLBACK: failure}
    with patch("custom_components.hazard_analysis.monitor.ANALYSIS_TIMEOUT_S", 0.05):
        assert await _analyze(hass, monitor)
    assert [call["entity_id"] for call in ai.calls] == [ENGINE, TEXT, FALLBACK]
    assert _state(hass, f"sensor.{P}_flood") == "2"
    assert _state(hass, f"sensor.{P}_summary").startswith("Highest risk: flood, level 2 (medium).")
    assert hass.states.get(f"sensor.{P}_recommendation").attributes["action_required"] is True
    assert _state(hass, f"binary_sensor.{P}_problem") == "off"
    assert monitor.text_engine is None
    assert TEXT in monitor.diagnostics()["text_error"] and "(texts) failed" in caplog.text

    ai.answers[FALLBACK] = {"summary": "From the fallback.", "recommendation": "Dry the floor"}
    ai.answers[TEXT] = HomeAssistantError("down")
    assert await _analyze(hass, monitor)
    assert _state(hass, f"sensor.{P}_summary") == "From the fallback."
    assert monitor.text_engine == FALLBACK


# -------------------------------------------------------- decision engine


class FakeDecision:
    """A decision action, in a made-up domain."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.answer: Any = decision()
        self.calls: list[dict[str, Any]] = []
        domain, service = DECISION.split(".")
        hass.services.async_register(domain, service, self._handle, supports_response=SupportsResponse.ONLY)

    async def _handle(self, call: ServiceCall) -> dict[str, Any]:
        self.calls.append(dict(call.data))
        if self.answer == "hang":
            await asyncio.sleep(3600)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


DECIDE = {"category_engine": "decision", "decision_action": DECISION}


@pytest.fixture
def decider(hass: HomeAssistant, ai: FakeAI) -> FakeDecision:
    return FakeDecision(hass)


async def test_decision_engine(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    monitor = await _setup(hass, **DECIDE)
    decider.answer = decision(smoke=2)
    assert await _analyze(hass, monitor)

    assert ai.calls == [] and len(decider.calls) == 1
    call = decider.calls[0]
    assert set(call) == {"questions", "images", "state"}  # no model unless configured
    assert call["images"] == CAMERAS
    assert call["state"].index(f"1. {CAMERAS[0]}") < call["state"].index(f"2. {CAMERAS[1]}")
    assert call["questions"] == questions() and len(call["questions"]) == 5
    assert all(q["type"] == "score" and len(q["criteria"]) == 5 for q in call["questions"].values())

    risk = hass.states.get(f"sensor.{P}_risk_level")
    assert risk.state == "medium" and risk.attributes["category_engine"] == "decision"
    assert hass.states.get(f"sensor.{P}_smoke").attributes["probabilities"] == [0.01, 0.01, 0.96, 0.01, 0.01]
    assert _state(hass, f"sensor.{P}_confidence") == "8"
    assert _state(hass, f"sensor.{P}_summary").startswith("Highest risk: smoke, level 2 (medium).")
    assert (monitor.last_engine, monitor.text_engine, monitor.text_error) == (DECISION, None, None)
    assert monitor.diagnostics()["probabilities"]["smoke"][2] == 0.96

    # Stored and restored.
    await hass.config_entries.async_reload(monitor.entry.entry_id)
    await hass.async_block_till_done()
    risk = hass.states.get(f"sensor.{P}_risk_level")
    assert risk.state == "medium" and risk.attributes["category_engine"] == "decision"
    assert monitor.entry.runtime_data.text_engine is None
    assert "probabilities" in hass.states.get(f"sensor.{P}_smoke").attributes


async def test_decision_model_and_text_engine(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    # The main AI Task entity does not score here, so it may write the texts.
    monitor = await _setup(hass, **DECIDE, decision_model="custom-name", text_ai_task_entity=ENGINE)
    decider.answer = decision(accident=3)
    ai.answers[ENGINE] = {"summary": "A person on the floor.", "recommendation": "Help them"}
    assert await _analyze(hass, monitor)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert decider.calls[0]["model"] == "custom-name"
    assert len(ai.calls) == 1 and tuple(ai.calls[0]["structure"]) == TEXT_FIELDS
    assert "- **accident**: 3 (high)" in ai.calls[0]["instructions"]
    assert _state(hass, f"sensor.{P}_summary") == "A person on the floor."
    assert (monitor.last_engine, monitor.text_engine) == (DECISION, ENGINE)


DECIDE_TEXTS = {**DECIDE, "text_ai_task_entity": TEXT}
WRITTEN = {"summary": "Haze near the bench.", "recommendation": "Ventilate"}


async def _tick(hass: HomeAssistant, monitor: HazardMonitor, freezer, minutes: float = 0) -> None:
    """One periodic analysis, with the texts that follow it."""
    freezer.tick(timedelta(minutes=minutes))
    assert await monitor.async_analyze("periodic")
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_texts_follow_their_own_schedule(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision, freezer) -> None:
    monitor = await _setup(hass, **DECIDE_TEXTS)
    ai.answers[TEXT] = WRITTEN
    await _tick(hass, monitor, freezer)
    await _tick(hass, monitor, freezer, 60)
    await monitor.async_analyze("manual")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ai.calls == []  # every level is 0
    assert _state(hass, f"sensor.{P}_summary") == "The area looks clear."

    decider.answer = decision(smoke=1)
    await _tick(hass, monitor, freezer, 2)
    assert len(ai.calls) == 1
    assert _state(hass, f"sensor.{P}_summary") == WRITTEN["summary"]
    await _tick(hass, monitor, freezer, 2)  # same levels: the texts stay, without a call
    assert len(ai.calls) == 1 and monitor.text_engine == TEXT
    assert _state(hass, f"sensor.{P}_summary") == WRITTEN["summary"]
    await _tick(hass, monitor, freezer, 8)
    assert len(ai.calls) == 2

    decider.answer = decision(smoke=1, other=1)  # other levels, no rise: standard text until it is time
    await _tick(hass, monitor, freezer, 2)
    assert len(ai.calls) == 2 and monitor.text_engine is None
    assert _state(hass, f"sensor.{P}_summary").startswith("Highest risk: smoke")

    decider.answer = decision(smoke=2)  # a rise does not wait
    await _tick(hass, monitor, freezer, 1)
    assert len(ai.calls) == 3
    assert len(decider.calls) == 8
    await monitor.async_analyze("manual")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(ai.calls) == 4


async def test_slow_texts_do_not_delay_levels_and_alerts(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision, freezer
) -> None:
    pushes = async_mock_service(hass, "notify", "mobile_app_phone")
    monitor = await _setup(hass, **DECIDE_TEXTS, notify_services=["mobile_app_phone"])
    ai.answers[TEXT] = "hang"
    decider.answer = decision(smoke=1)
    assert await monitor.async_analyze("periodic")
    await hass.async_block_till_done()
    assert not monitor.running and len(ai.calls) == 1
    assert _state(hass, f"sensor.{P}_smoke") == "1"

    decider.answer = decision(fire=4)
    assert await monitor.async_analyze("periodic")
    await hass.async_block_till_done()
    assert _state(hass, f"sensor.{P}_fire") == "4"
    assert len(pushes) == 1 and "fire" in pushes[0].data["message"]
    assert len(ai.calls) == 1  # one text call at a time
    await monitor.async_stop()


async def test_texts_about_an_old_scene_are_dropped(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision, freezer
) -> None:
    monitor = await _setup(hass, **DECIDE_TEXTS)
    old, new = ({"summary": "Old scene.", "recommendation": "A"}, {"summary": "New scene.", "recommendation": "B"})
    release = asyncio.Event()
    shown: list[str | None] = []

    async def write(_engine: str, levels: dict[str, int]) -> dict[str, Any]:
        if levels["smoke"]:
            await release.wait()
            return {**old, "action_required": True}
        shown.append(monitor.summary)
        return {**new, "action_required": True}

    with patch.object(monitor, "_async_texts", write):
        decider.answer = decision(smoke=1)
        assert await monitor.async_analyze("periodic")
        decider.answer = decision(fire=3)
        assert await monitor.async_analyze("periodic")
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert shown and shown[0].startswith("Highest risk: fire")  # "Old scene." never appeared
    assert _state(hass, f"sensor.{P}_summary") == "New scene."


async def test_failed_texts_after_a_decision_are_retried(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision, freezer
) -> None:
    monitor = await _setup(hass, **DECIDE_TEXTS)
    ai.answers[TEXT] = HomeAssistantError("down")
    decider.answer = decision(smoke=1)
    await _tick(hass, monitor, freezer)
    assert monitor.last_error is None and TEXT in monitor.text_error
    assert _state(hass, f"sensor.{P}_summary").startswith("Highest risk: smoke")
    ai.answers[TEXT] = WRITTEN
    await _tick(hass, monitor, freezer, 2)
    assert len(ai.calls) == 1
    await _tick(hass, monitor, freezer, 3)
    assert len(ai.calls) == 2 and monitor.text_error is None
    assert _state(hass, f"sensor.{P}_summary") == WRITTEN["summary"]


async def test_decision_state_survives_template_rendering(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision
) -> None:
    area = "lab {{ 1 + 1 }} {% endraw %} {# note #} {{ states.x"
    rules = "Mine {{ 2 + 2 }} {%- endraw -%}\n\n[[area]]"
    monitor = await _setup(
        hass, **DECIDE, area_description=area, use_custom_prompt=True, custom_prompt=rules,
        environment_sensors=["sensor.odd"],
    )  # fmt: skip
    hass.states.async_set("sensor.odd", "5", {"friendly_name": "Odd {{ 3 + 3 }}"})
    assert await _analyze(hass, monitor)
    rendered = Template(decider.calls[0]["state"], hass).async_render(parse_result=False)
    for text in ("Mine {{ 2 + 2 }}", "lab {{ 1 + 1 }}", "{# note #}", "{{ states.x", "Odd {{ 3 + 3 }}"):
        assert text in rendered
    assert "raw %}" not in rendered.replace("{ % endraw %}", "").replace("{ %- endraw -%}", "")
    assert "[[" not in rendered and "dark or tidy scene" in rendered


@pytest.mark.parametrize(
    "failure", ["hang", HomeAssistantError("camera down"), TypeError("bug"), {}, decision(fire={"score": None})]
)
async def test_decision_failure_falls_back(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision, failure: Any
) -> None:
    monitor = await _setup(hass, **DECIDE, fallback_ai_task_entity=FALLBACK)
    assert await _analyze(hass, monitor)
    decider.answer = failure
    ai.answers[FALLBACK] = reading(other=1, summary="From the fallback.")
    with patch("custom_components.hazard_analysis.monitor.ANALYSIS_TIMEOUT_S", 0.05):
        assert await _analyze(hass, monitor)
    assert [call["entity_id"] for call in ai.calls] == [FALLBACK]
    assert "summary" in ai.calls[0]["structure"]  # the complete call
    risk = hass.states.get(f"sensor.{P}_risk_level")
    assert risk.state == "low" and risk.attributes["category_engine"] == "ai_task"
    assert _state(hass, f"sensor.{P}_summary") == "From the fallback."
    assert "probabilities" not in hass.states.get(f"sensor.{P}_fire").attributes
    assert monitor.last_error is None


async def test_decision_failure_without_fallback(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    monitor = await _setup(hass, **DECIDE)
    decider.answer = HomeAssistantError("down")
    assert not await _analyze(hass, monitor)
    assert ai.calls == []  # the idle main entity never receives the images
    assert DECISION in monitor.last_error

    hass.services.async_remove(*DECISION.split("."))
    assert not await _analyze(hass, monitor)
    assert _state(hass, f"binary_sensor.{P}_problem") == "on"


async def test_decision_hysteresis_and_alerts(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    pushes = async_mock_service(hass, "notify", "mobile_app_phone")
    monitor = await _setup(hass, **DECIDE, notify_services=["mobile_app_phone"])
    decider.answer = decision(fire=4)
    await _analyze(hass, monitor)
    assert _state(hass, f"binary_sensor.{P}_hazard") == "on"
    assert len(pushes) == 1 and pushes[0].data["title"].startswith("🚨")

    decider.answer = decision()
    await _analyze(hass, monitor)
    assert _state(hass, f"sensor.{P}_fire") == "4" and monitor.deescalation_pending
    await _analyze(hass, monitor)
    assert _state(hass, f"sensor.{P}_fire") == "0"
    assert len(pushes) == 2 and pushes[1].data["title"].startswith("✅")


# ---------------------------------------------------------- custom prompt


async def test_custom_prompt_reaches_every_call(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    prompt = {"use_custom_prompt": True, "custom_prompt": "My own rules."}
    monitor = await _setup(hass, **prompt, text_ai_task_entity=TEXT)
    ai.answers[TEXT] = {"summary": "A", "recommendation": "B"}
    await _analyze(hass, monitor)
    assert len(ai.calls) == 2
    assert all(call["instructions"].startswith("My own rules.") for call in ai.calls)

    with patch.object(HazardMonitor, "async_start"):
        hass.config_entries.async_update_entry(monitor.entry, options={**prompt, **DECIDE})
        await hass.async_block_till_done()
    await _analyze(hass, monitor.entry.runtime_data)
    assert decider.calls[0]["state"].startswith("My own rules.")
    assert "Evidence only" not in decider.calls[0]["state"]


async def test_custom_prompt_is_redacted(hass: HomeAssistant, ai: FakeAI) -> None:
    monitor = await _setup(hass, use_custom_prompt=True, custom_prompt="My own rules.")
    data = await async_get_config_entry_diagnostics(hass, monitor.entry)
    assert "My own rules." not in str(data)


# --------------------------------------------- cadence of the decision engine


def _wait(monitor: HazardMonitor) -> timedelta:
    return monitor.next_due() - monitor.last_attempt


async def test_decision_schedule(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    hass.states.async_set("binary_sensor.area_occupancy", "off")
    monitor = await _setup(hass, **DECIDE, occupancy_entity="binary_sensor.area_occupancy")
    assert monitor.diagnostics()["cadence_profile"] == "decision"  # before any reading
    await _analyze(hass, monitor)
    assert _wait(monitor) == timedelta(minutes=8)
    hass.states.async_set("binary_sensor.area_occupancy", "on")
    assert _wait(monitor) == timedelta(minutes=4)
    decider.answer = decision(flood=2)
    await _analyze(hass, monitor)
    assert _wait(monitor) == timedelta(minutes=1)


async def test_decision_backs_off_while_calm(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    occupancy = "binary_sensor.area_occupancy"
    hass.states.async_set(occupancy, "on")
    monitor = await _setup(hass, **DECIDE, occupancy_entity=occupancy)
    monitor._unsubs.append(async_track_state_change_event(hass, [occupancy], monitor._on_occupancy))
    waits = []
    for _ in range(4):
        await _analyze(hass, monitor)
        waits.append(_wait(monitor).total_seconds() / 60)
    assert waits == [4, 8, 16, 16]  # the first reading changes the levels from unknown to 0

    with patch.object(HazardMonitor, "async_start"):  # the back-off survives a restart
        await hass.config_entries.async_reload(monitor.entry.entry_id)
        await hass.async_block_till_done()
    monitor = monitor.entry.runtime_data
    monitor._unsubs.append(async_track_state_change_event(hass, [occupancy], monitor._on_occupancy))
    assert _wait(monitor) == timedelta(minutes=16)

    hass.states.async_set(occupancy, "off")
    assert _wait(monitor) == timedelta(minutes=60)
    hass.states.async_set(occupancy, "on")  # someone came in
    await hass.async_block_till_done()
    assert _wait(monitor) == timedelta(minutes=4)

    decider.answer = decision(smoke=1)
    await _analyze(hass, monitor)
    await _analyze(hass, monitor)
    assert _wait(monitor) == timedelta(minutes=4)
    decider.answer = decision(smoke=2)  # a risk: back to the table at once
    await _analyze(hass, monitor)
    assert _wait(monitor) == timedelta(minutes=1)


async def test_decision_retry_keeps_the_profile(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    hass.states.async_set("binary_sensor.area_occupancy", "off")
    monitor = await _setup(hass, **DECIDE, occupancy_entity="binary_sensor.area_occupancy")
    await _analyze(hass, monitor)
    decider.answer = HomeAssistantError("down")
    assert not await _analyze(hass, monitor)
    assert _wait(monitor) == timedelta(minutes=2)


async def test_decision_switched_on_after_ai_task_readings(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision
) -> None:
    monitor = await _setup(hass)
    await _analyze(hass, monitor)
    assert monitor.diagnostics()["cadence_profile"] == "ai_task"
    with patch.object(HazardMonitor, "async_start"):
        hass.config_entries.async_update_entry(monitor.entry, options=DECIDE)
        await hass.async_block_till_done()
    assert monitor.entry.runtime_data.diagnostics()["cadence_profile"] == "decision"


@pytest.mark.parametrize(("options", "minutes"), [({}, 10), (DECIDE, 2)])
async def test_occupancy_cooldown(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision, freezer, options: dict[str, Any], minutes: int
) -> None:
    occupancy = "binary_sensor.area_occupancy"
    hass.states.async_set(occupancy, "off")
    monitor = await _setup(hass, **options, occupancy_entity=occupancy)
    monitor._unsubs.append(async_track_state_change_event(hass, [occupancy], monitor._on_occupancy))
    await _analyze(hass, monitor)
    calls = decider.calls if options else ai.calls

    async def enter() -> None:
        hass.states.async_set(occupancy, "off")
        hass.states.async_set(occupancy, "on")
        await hass.async_block_till_done(wait_background_tasks=True)

    freezer.tick(timedelta(minutes=minutes, seconds=-5))
    await enter()
    assert len(calls) == 1
    freezer.tick(timedelta(seconds=10))
    await enter()
    assert len(calls) == 2


@pytest.mark.parametrize(("options", "minutes"), [({}, 90), (DECIDE, 75)])
async def test_problem_when_stale(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision, freezer, options: dict[str, Any], minutes: int
) -> None:
    monitor = await _setup(hass, **options)
    await _analyze(hass, monitor)
    with patch.object(HazardMonitor, "schedule"):  # no new analysis starts
        freezer.tick(timedelta(minutes=minutes, seconds=-5))
        monitor._on_tick()
        await hass.async_block_till_done()
        assert _state(hass, f"binary_sensor.{P}_problem") == "off"
        freezer.tick(timedelta(seconds=10))
        monitor._on_tick()
        await hass.async_block_till_done()
        assert _state(hass, f"binary_sensor.{P}_problem") == "on"
    await _analyze(hass, monitor)
    assert _state(hass, f"binary_sensor.{P}_problem") == "off"


async def test_fallback_uses_the_ai_task_cadence(hass: HomeAssistant, ai: FakeAI, decider: FakeDecision) -> None:
    monitor = await _setup(hass, **DECIDE, fallback_ai_task_entity=FALLBACK)
    ai.answers[FALLBACK] = SAFE
    decider.answer = HomeAssistantError("down")
    await _analyze(hass, monitor)
    assert monitor.diagnostics()["cadence_profile"] == "ai_task"
    assert _wait(monitor) == timedelta(minutes=15)

    with patch.object(HazardMonitor, "async_start"):
        await hass.config_entries.async_reload(monitor.entry.entry_id)
        await hass.async_block_till_done()
    monitor = monitor.entry.runtime_data
    assert _wait(monitor) == timedelta(minutes=15)  # remembered after a restart

    decider.answer = decision()
    await _analyze(hass, monitor)
    assert monitor.diagnostics()["cadence_profile"] == "decision"
    assert _wait(monitor) == timedelta(minutes=8)  # the levels did not change: calm since the fallback


# ------------------------------------------------ evidence on rising risk


@pytest.mark.parametrize("options", [{}, DECIDE])
async def test_evidence_only_when_the_risk_rises(
    hass: HomeAssistant, ai: FakeAI, decider: FakeDecision, dirs: Path, options: dict[str, Any]
) -> None:
    monitor = await _setup(hass, **options, save_evidence=True)
    with patch.object(HazardMonitor, "_async_save_evidence", AsyncMock()) as save:

        async def step(level: int, stored: int, saved: bool) -> None:
            save.reset_mock()
            ai.answers[ENGINE] = reading(fire=level)
            decider.answer = decision(fire=level)
            assert await _analyze(hass, monitor)
            assert monitor.max_level == stored
            assert [call.args for call in save.await_args_list] == ([(stored,)] if saved else [])

        await step(0, 0, False)
        await step(3, 3, True)
        await step(3, 3, False)
        await step(4, 4, True)
        await step(4, 4, False)
        await step(2, 4, False)  # lower reading, waiting for confirmation
        await step(2, 2, False)  # confirmed
        await step(3, 3, True)
        await step(2, 3, False)
        await step(3, 3, False)  # the stored level never went down
        await step(4, 4, True)
        await step(3, 4, False)
        await step(3, 3, False)


async def test_no_evidence_after_a_restart_at_the_same_level(hass: HomeAssistant, ai: FakeAI, dirs: Path) -> None:
    monitor = await _setup(hass, save_evidence=True)
    ai.answers[ENGINE] = reading(fire=3)
    save = AsyncMock()
    with (
        patch.object(HazardMonitor, "_async_save_evidence", save),
        patch.object(HazardMonitor, "async_start"),
    ):
        await _analyze(hass, monitor)
        assert save.await_count == 1
        await hass.config_entries.async_reload(monitor.entry.entry_id)
        await hass.async_block_till_done()
        restarted = monitor.entry.runtime_data
        assert restarted is not monitor and restarted.max_level == 3
        await _analyze(hass, restarted)
        assert save.await_count == 1
