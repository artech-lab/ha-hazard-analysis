# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure functions of the hazard analysis: no Home Assistant imports.

AI response -> validated, clamped reading -> hysteresis -> stored levels
stored levels + context -> minutes until the next analysis
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
import math
from typing import Any

from .const import (
    ALERT_LEVEL,
    CADENCE_AI_TASK,
    CADENCE_TEXTS,
    DECISION_THRESHOLD,
    HAZARDS,
    LEVELS,
    MAX_CALM_STEPS,
    MAX_CONFIDENCE,
    MAX_LEVEL,
    MAX_TEXT,
    CadenceProfile,
)


class InvalidResponse(ValueError):
    """The AI response is missing a field or a field is not numeric."""


@dataclass(frozen=True, slots=True)
class Reading:
    """One validated analysis."""

    levels: dict[str, int]
    confidence: int
    summary: str
    recommendation: str
    action_required: bool
    # Probability of each level, by category: decision engine only.
    probabilities: dict[str, list[float]] = field(default_factory=dict)

    @property
    def max_level(self) -> int:
        """Highest level among the categories."""
        return max(self.levels.values(), default=0)


def _number(data: Mapping[str, Any], key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool):
        raise InvalidResponse(key)
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise InvalidResponse(key) from None
    if not math.isfinite(number):
        raise InvalidResponse(key)
    return number


def _clamp(value: float, high: int) -> int:
    return max(0, min(high, round(value)))


def _text(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1].rstrip() + "…"


def parse_reading(data: Any, no_action: str) -> Reading:
    """Validate an AI response.

    Out-of-range numbers are clamped (a 7 becomes 4: fail-safe towards an
    alarm). A missing or non-numeric field raises ``InvalidResponse`` and the
    stored values stay untouched.
    """
    if not isinstance(data, Mapping):
        raise InvalidResponse("data")
    levels = {key: _clamp(_number(data, key), MAX_LEVEL) for key in HAZARDS}
    confidence = _clamp(_number(data, "confidence"), MAX_CONFIDENCE)
    return Reading(levels=levels, confidence=confidence, **_texts(data, no_action))


def parse_scores(data: Any) -> Reading:
    """Validate an AI response with the levels and the confidence only."""
    return parse_reading(data, "")


def _texts(data: Mapping[str, Any], no_action: str) -> dict[str, Any]:
    recommendation = _text(data.get("recommendation"))
    normalized = recommendation.lower().rstrip(". ")
    action_required = bool(normalized) and normalized not in {no_action.lower(), "none", "n/a", "-"}
    return {
        "summary": _text(data.get("summary")),
        "recommendation": recommendation if action_required else no_action,
        "action_required": action_required,
    }


def parse_texts(data: Any, no_action: str) -> dict[str, Any]:
    """Validate the answer of a separate text engine: the text fields of a ``Reading``."""
    if not isinstance(data, Mapping):
        raise InvalidResponse("data")
    for key in ("summary", "recommendation"):
        if not _text(data.get(key)):
            raise InvalidResponse(key)
    return _texts(data, no_action)


def _probabilities(value: Any) -> list[float] | None:
    """Probabilities of the levels 0-4, ``None`` when missing or malformed."""
    if not isinstance(value, Mapping):
        return None
    by_level = {str(key): probability for key, probability in value.items()}
    try:
        result = [max(0.0, min(1.0, _number(by_level, str(level)))) for level in range(MAX_LEVEL + 1)]
    except InvalidResponse:
        return None
    return result if any(result) else None


def decision_level(probabilities: list[float]) -> int:
    """Highest level N with P(>=N) at or above the threshold.

    An answer split between "none" and "critical" is critical, not the "medium"
    of their average: fail-safe towards an alarm.
    """
    for level in range(MAX_LEVEL, 0, -1):
        if sum(probabilities[level:]) >= DECISION_THRESHOLD - 1e-9:  # float rounding
            return level
    return 0


def parse_decision(response: Any) -> Reading:
    """Validate the answers of a decision engine. The texts are left empty."""
    answers = response.get("answers") if isinstance(response, Mapping) else None
    if not isinstance(answers, Mapping):
        raise InvalidResponse("answers")
    levels: dict[str, int] = {}
    probabilities: dict[str, list[float]] = {}
    confidences: list[float] = []
    for key in HAZARDS:
        answer = answers.get(key)
        if not isinstance(answer, Mapping):
            raise InvalidResponse(key)
        try:
            score = _number(answer, "score")
        except InvalidResponse:
            raise InvalidResponse(f"{key}.score") from None
        if (values := _probabilities(answer.get("probabilities"))) is None:
            levels[key] = _clamp(score, MAX_LEVEL)
        else:
            levels[key] = decision_level(values)
            probabilities[key] = [round(value, 4) for value in values]
        # Informative only: a missing confidence must not discard the levels.
        with suppress(InvalidResponse):
            confidences.append(max(0.0, min(1.0, _number(answer, "confidence"))))
    mean = sum(confidences) / len(confidences) if confidences else 0
    return Reading(
        levels=levels,
        confidence=max(1, _clamp(mean * MAX_CONFIDENCE, MAX_CONFIDENCE)),
        summary="",
        recommendation="",
        action_required=False,
        probabilities=probabilities,
    )


def apply_hysteresis(current_max: int, reading: Reading, pending: bool) -> tuple[bool, bool]:
    """Escalate at once, de-escalate only after two consecutive lower readings.

    Returns ``(write_levels, deescalation_pending)``. Confidence and texts are
    always written; only the levels wait for the confirmation.
    """
    if reading.max_level >= current_max:
        return True, False
    if not pending:
        return False, True
    return True, False


def should_save_evidence(previous_max: int, new_max: int) -> bool:
    """Whether the stored level (after the hysteresis) rose to the alert level or above it."""
    return new_max >= ALERT_LEVEL and new_max > previous_max


def cadence_minutes(
    level: int,
    active: bool,
    last_failed: bool = False,
    profile: CadenceProfile = CADENCE_AI_TASK,
    calm: int = 0,
) -> int:
    """Minutes to wait after the last analysis.

    ``calm`` counts the analyses in a row that left the levels unchanged: with
    a profile that has limits, each one doubles the wait up to the limit.
    """
    index = max(0, min(MAX_LEVEL, level))
    minutes = (profile.active if active else profile.idle)[index]
    if (limits := profile.active_max if active else profile.idle_max) is not None:
        minutes = min(minutes * 2 ** max(0, min(MAX_CALM_STEPS, calm)), max(minutes, limits[index]))
    return min(minutes, profile.retry) if last_failed else minutes


def next_calm(calm: int, before: Mapping[str, int | None], after: Mapping[str, int | None], pending: bool) -> int:
    """Analyses in a row with unchanged levels; a change or a pending de-escalation starts again."""
    return min(MAX_CALM_STEPS, calm + 1) if before == after and not pending else 0


def texts_due(level: int, asked: int | None, elapsed: float, active: bool, last_failed: bool = False) -> bool:
    """Whether the text engine has to explain the last decision.

    ``asked`` is the highest level of the previous call (``None``: never called)
    and ``elapsed`` the minutes since it ended. Level 0 needs no explanation; a
    rise is explained at once, anything else at the cadence of its level.
    """
    if level <= 0:
        return False
    if asked is None or level > asked:
        return True
    return elapsed >= cadence_minutes(level, active, last_failed, CADENCE_TEXTS)


def level_name(level: int) -> str:
    """``none`` … ``critical``."""
    return LEVELS[max(0, min(MAX_LEVEL, level))]
