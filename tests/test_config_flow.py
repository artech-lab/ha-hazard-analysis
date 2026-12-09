"""Tests for the config and options flows."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service import async_set_service_schema
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hazard_analysis import config_flow
from custom_components.hazard_analysis.config_flow import _async_decision_actions
from custom_components.hazard_analysis.const import CONFIG_VERSION, DOMAIN, MAX_CUSTOM_PROMPT
from custom_components.hazard_analysis.monitor import HazardMonitor
from custom_components.hazard_analysis.prompt import default_rules

from .common import CAMERAS, DECISION, ENGINE, FALLBACK, add_engines

USER_INPUT = {"name": "Hazard monitor", "cameras": CAMERAS, "ai_task_entity": ENGINE}


def _options_input(
    engines: dict[str, Any] | None = None, prompt: dict[str, Any] | None = None, **values: Any
) -> dict[str, Any]:
    """The options form as the frontend sends it, with its sections."""
    return {
        "cameras": CAMERAS,
        "engines": {"ai_task_entity": ENGINE, **(engines or {})},
        "prompt": prompt or {},
        "save_evidence": False,
        **values,
    }


async def test_user_flow(hass: HomeAssistant) -> None:
    add_engines(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    with patch("custom_components.hazard_analysis.monitor.HazardMonitor.async_start"):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], dict(USER_INPUT))
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Hazard monitor"
    assert result["data"]["cameras"] == CAMERAS
    assert result["data"]["save_evidence"] is False
    assert hass.states.get("sensor.hazard_monitor_risk_level") is not None
    assert hass.states.get("button.hazard_monitor_analyze_now") is not None


async def test_user_flow_aborts_without_ai_task(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_ai_task"


async def test_user_flow_errors(hass: HomeAssistant) -> None:
    add_engines(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    bad = {**USER_INPUT, "cameras": [f"camera.view_{n}" for n in range(5)]}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], bad)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"cameras": "camera_count"}


async def test_options_flow(hass: HomeAssistant) -> None:
    add_engines(hass, ENGINE, FALLBACK)
    entry = MockConfigEntry(domain=DOMAIN, title="Hazard monitor", data={"cameras": CAMERAS, "ai_task_entity": ENGINE})
    entry.add_to_hass(hass)
    with patch("custom_components.hazard_analysis.monitor.HazardMonitor.async_start"):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.FORM
        same = _options_input({"fallback_ai_task_entity": ENGINE}, save_evidence=True)
        result = await hass.config_entries.options.async_configure(result["flow_id"], same)
        assert result["errors"] == {"engines": "same_engine"}

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], _options_input({"fallback_ai_task_entity": FALLBACK})
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
    monitor = entry.runtime_data
    assert monitor.engines == [ENGINE, FALLBACK]
    assert monitor.save_evidence is False
    assert monitor.occupancy is None
    assert monitor.evidence_days == 15


async def _options_form(hass: HomeAssistant, tmp_path: Path) -> str:
    hass.config.config_dir = str(tmp_path)
    hass.config.media_dirs = {"local": str(tmp_path / "media")}
    add_engines(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hazard monitor",
        data={"cameras": CAMERAS, "ai_task_entity": ENGINE},
        version=CONFIG_VERSION,
    )
    entry.add_to_hass(hass)
    return (await hass.config_entries.options.async_init(entry.entry_id))["flow_id"]


@pytest.mark.parametrize(
    ("folder", "error"),
    [
        ("relative/path", "evidence_path_absolute"),
        ("{tmp}/media", "evidence_path_media"),
        ("{tmp}/private/../media/x", "evidence_path_media"),
        ("{tmp}/link", "evidence_path_media"),
        ("{tmp}/www/evidence", "evidence_path_www"),
        ("{tmp}/file", "evidence_path_not_writable"),
    ],
)
async def test_options_flow_refuses_evidence_path(hass: HomeAssistant, tmp_path: Path, folder: str, error: str) -> None:
    (tmp_path / "file").touch()
    (tmp_path / "link").symlink_to(tmp_path / "media")
    flow_id = await _options_form(hass, tmp_path)
    result = await hass.config_entries.options.async_configure(
        flow_id, _options_input(save_evidence=True, evidence_path=folder.format(tmp=tmp_path))
    )
    assert result["errors"] == {"evidence_path": error}
    assert not (tmp_path / "media").exists() and not (tmp_path / "www").exists()


@pytest.mark.parametrize("save", [True, False])
async def test_options_flow_accepts_evidence_path(hass: HomeAssistant, tmp_path: Path, save: bool) -> None:
    flow_id = await _options_form(hass, tmp_path)
    folder = tmp_path / "private" / "evidence"
    result = await hass.config_entries.options.async_configure(
        flow_id,
        _options_input(save_evidence=save, evidence_path=f" {folder} ", evidence_retention_days=7),
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["evidence_path"] == str(folder)
    assert result["data"]["evidence_retention_days"] == 7
    assert folder.is_dir() is save  # created only when saving is enabled
    assert not save or list(folder.iterdir()) == []


@pytest.mark.parametrize("days", [0, 366])
async def test_options_flow_retention_range(hass: HomeAssistant, tmp_path: Path, days: int) -> None:
    flow_id = await _options_form(hass, tmp_path)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            flow_id,
            _options_input(evidence_retention_days=days),
        )


async def test_user_flow_refuses_public_default_folder(hass: HomeAssistant, tmp_path: Path) -> None:
    add_engines(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    hass.config.config_dir = str(tmp_path)
    hass.config.media_dirs = {"local": str(tmp_path)}  # the whole configuration folder is a media folder
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**USER_INPUT, "save_evidence": True})
    assert result["errors"] == {"save_evidence": "evidence_path_media"}


# ------------------------------------------------------- engines and prompt


def _fields(result: dict[str, Any], section: str) -> dict[str, Any]:
    schema = result["data_schema"].schema[section].schema.schema
    return {str(key): (key, value) for key, value in schema.items()}


async def test_options_are_saved_flat(hass: HomeAssistant, tmp_path: Path) -> None:
    flow_id = await _options_form(hass, tmp_path)
    result = await hass.config_entries.options.async_configure(
        flow_id,
        _options_input(
            {"category_engine": "decision", "decision_action": f" {DECISION} ", "text_ai_task_entity": FALLBACK},
            {"use_custom_prompt": True, "custom_prompt": "Mine. [[area]]"},
        ),
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert "engines" not in data and "prompt" not in data
    assert data["category_engine"] == "decision" and data["decision_action"] == DECISION
    assert data["ai_task_entity"] == ENGINE and data["text_ai_task_entity"] == FALLBACK
    assert data["fallback_ai_task_entity"] is None and data["decision_model"] == ""
    assert data["use_custom_prompt"] is True and data["custom_prompt"] == "Mine. [[area]]"


@pytest.mark.parametrize(
    ("engines", "prompt", "errors"),
    [
        ({"category_engine": "decision"}, {}, {"engines": "decision_action_required"}),
        ({"category_engine": "decision", "decision_action": "ask"}, {}, {"engines": "decision_action_required"}),
        ({}, {"use_custom_prompt": True}, {"prompt": "custom_prompt_empty"}),
        ({}, {"use_custom_prompt": True, "custom_prompt": " "}, {"prompt": "custom_prompt_empty"}),
        ({}, {"use_custom_prompt": True, "custom_prompt": "[[view]]"}, {"prompt": "custom_prompt_placeholder"}),
        (
            {},
            {"use_custom_prompt": True, "custom_prompt": "x" * (MAX_CUSTOM_PROMPT + 1)},
            {"prompt": "custom_prompt_too_long"},
        ),
    ],
)
async def test_options_errors(
    hass: HomeAssistant, tmp_path: Path, engines: dict[str, Any], prompt: dict[str, Any], errors: dict[str, str]
) -> None:
    flow_id = await _options_form(hass, tmp_path)
    result = await hass.config_entries.options.async_configure(flow_id, _options_input(engines, prompt))
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    strings = json.loads((Path(config_flow.__file__).parent / "translations" / "en.json").read_text(encoding="utf-8"))
    assert set(errors.values()) <= set(strings["options"]["error"])


async def test_main_engine_can_back_up_the_decision_engine(hass: HomeAssistant, tmp_path: Path) -> None:
    flow_id = await _options_form(hass, tmp_path)
    engines = {"category_engine": "decision", "decision_action": DECISION, "fallback_ai_task_entity": ENGINE}
    result = await hass.config_entries.options.async_configure(flow_id, _options_input(engines))
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_prompt_is_prefilled_and_kept(hass: HomeAssistant, tmp_path: Path) -> None:
    flow_id = await _options_form(hass, tmp_path)
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    # Turned off with the pre-filled text untouched: nothing to store.
    unused = {"use_custom_prompt": False, "custom_prompt": default_rules()}
    result = await hass.config_entries.options.async_configure(flow_id, _options_input(prompt=unused))
    assert result["data"]["custom_prompt"] == ""

    # Turned off with a personal text: kept, proposed again, not used.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    key, _ = _fields(result, "prompt")["custom_prompt"]
    assert key.description["suggested_value"] == default_rules()
    mine = {"use_custom_prompt": False, "custom_prompt": "Mine."}
    await hass.config_entries.options.async_configure(result["flow_id"], _options_input(prompt=mine))
    assert HazardMonitor(hass, entry, "0").rules is None
    result = await hass.config_entries.options.async_init(entry.entry_id)
    key, _ = _fields(result, "prompt")["custom_prompt"]
    assert key.description["suggested_value"] == "Mine."


async def test_decision_actions_are_discovered(hass: HomeAssistant, tmp_path: Path) -> None:
    async def handle(_call) -> dict[str, Any]:
        return {}

    def add(name: str, fields: dict[str, Any], response: SupportsResponse = SupportsResponse.ONLY) -> None:
        hass.services.async_register("test_decision", name, handle, supports_response=response)
        async_set_service_schema(hass, "test_decision", name, {"fields": fields})

    both = {"questions": {}, "images": {}}
    add("ask", {**both, "state": {}})
    add("ask_grouped", {"questions": {}, "advanced": {"fields": {"images": {}}}}, SupportsResponse.OPTIONAL)
    add("no_images", {"questions": {}})
    add("no_response", both, SupportsResponse.NONE)
    assert await _async_decision_actions(hass) == ["test_decision.ask", "test_decision.ask_grouped"]

    await _options_form(hass, tmp_path)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    _, field = _fields(result, "engines")["decision_action"]
    assert field.config["options"] == ["test_decision.ask", "test_decision.ask_grouped"]
    assert field.config["custom_value"] is True


async def test_options_of_an_older_version(hass: HomeAssistant) -> None:
    """Options saved by 1.1 have none of the new keys: no migration, no change of behaviour."""
    add_engines(hass, ENGINE, FALLBACK)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hazard monitor",
        data={"name": "Hazard monitor", "cameras": CAMERAS, "ai_task_entity": FALLBACK, "save_evidence": False},
        options={
            "cameras": CAMERAS,
            "ai_task_entity": ENGINE,
            "fallback_ai_task_entity": FALLBACK,
            "occupancy_entity": None,
            "workday_entity": None,
            "environment_sensors": [],
            "area_description": "",
            "notify_services": [],
            "save_evidence": False,
            "evidence_retention_days": 15,
            "evidence_path": "",
        },
        version=CONFIG_VERSION,
    )
    entry.add_to_hass(hass)
    before = dict(entry.options)
    with patch.object(HazardMonitor, "async_start"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert dict(entry.options) == before
    monitor = entry.runtime_data
    assert monitor.engines == [ENGINE, FALLBACK]
    assert (monitor.decision_action, monitor.text_ai_task, monitor.rules) == (None, None, None)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    engines = _fields(result, "engines")
    assert engines["category_engine"][0].default() == "ai_task"
    assert engines["ai_task_entity"][0].default() == ENGINE
    assert engines["fallback_ai_task_entity"][0].description == {"suggested_value": FALLBACK}
