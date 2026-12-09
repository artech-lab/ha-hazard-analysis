"""Helpers shared by the tests."""

from __future__ import annotations

from typing import Any

from homeassistant.components.ai_task import AITaskEntityFeature
from homeassistant.core import HomeAssistant

from custom_components.hazard_analysis.const import HAZARDS

ENGINE = "ai_task.vision"
FALLBACK = "ai_task.cloud"
DECISION = "test_decision.ask"
CAMERAS = ["camera.area_north", "camera.area_south"]

SAFE: dict[str, Any] = {
    "fire": 0,
    "smoke": 0,
    "flood": 0,
    "accident": 0,
    "other": 0,
    "confidence": 9,
    "summary": "The area looks clear.",
    "recommendation": "No action needed",
}


def reading(**values: Any) -> dict[str, Any]:
    """A fake AI response: the safe one with some fields changed."""
    return {**SAFE, **values}


def decision(**scores: Any) -> dict[str, Any]:
    """A fake decision answer: each category at level 0 unless given (a level or a whole answer)."""
    return {"answers": {key: _answer(scores.get(key, 0)) for key in HAZARDS}}


def _answer(value: Any) -> Any:
    if not isinstance(value, int):
        return value
    probabilities = {str(level): 0.96 if level == value else 0.01 for level in range(5)}
    return {"type": "score", "score": value, "probabilities": probabilities, "confidence": 0.8}


def add_engines(hass: HomeAssistant, *entity_ids: str) -> None:
    """Fake AI Task entities with image support."""
    features = AITaskEntityFeature.GENERATE_DATA | AITaskEntityFeature.SUPPORT_ATTACHMENTS
    for entity_id in entity_ids or (ENGINE,):
        hass.states.async_set(entity_id, "unknown", {"supported_features": int(features)})
