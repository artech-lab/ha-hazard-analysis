"""Pure functions: validation, hysteresis, cadence, prompt, texts."""

import pytest

from custom_components.hazard_analysis import notify_text
from custom_components.hazard_analysis.analysis import (
    InvalidResponse,
    apply_hysteresis,
    cadence_minutes,
    decision_level,
    level_name,
    next_calm,
    parse_decision,
    parse_reading,
    parse_scores,
    parse_texts,
    should_save_evidence,
    texts_due,
)
from custom_components.hazard_analysis.const import CADENCE_AI_TASK, CADENCE_DECISION, HAZARDS
from custom_components.hazard_analysis.prompt import (
    SCORE_FIELDS,
    TEXT_FIELDS,
    SensorReading,
    decision_state,
    default_rules,
    instructions,
    language,
    questions,
    structure,
    unknown_placeholders,
)

from .common import SAFE, decision, reading

NO_ACTION = "No action needed"


def test_parse_clamps_out_of_range_numbers() -> None:
    result = parse_reading(reading(fire=7, smoke=-2, flood="2", accident=2.6, confidence=14), NO_ACTION)
    assert result.levels == {"fire": 4, "smoke": 0, "flood": 2, "accident": 3, "other": 0}
    assert result.confidence == 10
    assert result.max_level == 4


@pytest.mark.parametrize("bad", [{"fire": None}, {"fire": "high"}, {"confidence": True}, {"other": float("nan")}])
def test_parse_rejects_missing_or_non_numeric(bad) -> None:
    with pytest.raises(InvalidResponse):
        parse_reading(reading(**bad), NO_ACTION)
    with pytest.raises(InvalidResponse):
        parse_reading({key: value for key, value in SAFE.items() if key != "smoke"}, NO_ACTION)
    with pytest.raises(InvalidResponse):
        parse_reading(None, NO_ACTION)


def test_parse_texts() -> None:
    result = parse_reading(reading(summary="  a\n b  " + "x" * 400), NO_ACTION)
    assert result.summary.startswith("a b") and len(result.summary) == 255
    assert result.action_required is False and result.recommendation == NO_ACTION
    for none in ("no action needed.", "NONE", ""):
        assert parse_reading(reading(recommendation=none), NO_ACTION).action_required is False
    act = parse_reading(reading(recommendation="Clear the exit"), NO_ACTION)
    assert act.action_required is True and act.recommendation == "Clear the exit"


def test_hysteresis() -> None:
    high = parse_reading(reading(fire=3), NO_ACTION)
    low = parse_reading(SAFE, NO_ACTION)
    assert apply_hysteresis(0, high, False) == (True, False)  # escalate
    assert apply_hysteresis(3, high, True) == (True, False)  # equal: write, clear the flag
    assert apply_hysteresis(3, low, False) == (False, True)  # first lower reading: wait
    assert apply_hysteresis(3, low, True) == (True, False)  # confirmed


def test_cadence() -> None:
    assert [cadence_minutes(level, True) for level in range(5)] == [15, 10, 5, 2, 1]
    assert [cadence_minutes(level, False) for level in range(5)] == [60, 30, 5, 2, 1]
    assert cadence_minutes(0, False, last_failed=True) == 5
    assert cadence_minutes(4, False, last_failed=True) == 1
    assert level_name(9) == "critical" and level_name(-1) == "none"


def test_cadence_profiles() -> None:
    def table(profile, active: bool, **kwargs) -> list[int]:
        return [cadence_minutes(level, active, profile=profile, **kwargs) for level in range(5)]

    assert table(CADENCE_AI_TASK, True) == [15, 10, 5, 2, 1]
    assert table(CADENCE_AI_TASK, False) == [60, 30, 5, 2, 1]
    assert table(CADENCE_DECISION, True) == [4, 2, 1, 1, 1]
    assert table(CADENCE_DECISION, False) == [8, 4, 1, 1, 1]
    for active in (True, False):  # retry after a failure
        assert table(CADENCE_AI_TASK, active, last_failed=True) == [5, 5, 5, 2, 1]
        assert table(CADENCE_DECISION, active, last_failed=True) == [2, 2, 1, 1, 1]
        assert table(CADENCE_DECISION, active, last_failed=True, calm=8) == [2, 2, 1, 1, 1]
    limits = [(p.occupancy_cooldown, p.retry, p.stale) for p in (CADENCE_AI_TASK, CADENCE_DECISION)]
    assert limits == [(10, 5, 90), (2, 2, 75)]


def test_calm_backoff() -> None:
    def waits(level: int, active: bool) -> list[int]:
        return [cadence_minutes(level, active, profile=CADENCE_DECISION, calm=calm) for calm in range(7)]

    assert waits(0, True) == [4, 8, 16, 16, 16, 16, 16]
    assert waits(0, False) == [8, 16, 32, 60, 60, 60, 60]
    assert waits(1, True) == [2, 4, 8, 8, 8, 8, 8]
    assert waits(1, False) == [4, 8, 16, 30, 30, 30, 30]
    for level in (2, 3, 4):  # a real risk never slows down
        assert set(waits(level, True) + waits(level, False)) == {1}
    assert cadence_minutes(0, True, calm=5) == 15  # the AI Task profile has no back-off
    assert CADENCE_DECISION.stale > max(CADENCE_DECISION.idle_max)

    zero, smoke = dict.fromkeys(HAZARDS, 0), {**dict.fromkeys(HAZARDS, 0), "smoke": 1}
    assert next_calm(2, zero, zero, False) == 3
    assert next_calm(8, zero, zero, False) == 8
    assert next_calm(3, zero, smoke, False) == 0
    assert next_calm(3, smoke, smoke, True) == 0  # a lower reading waits for its confirmation


def test_should_save_evidence() -> None:
    rises = {(0, 3), (0, 4), (1, 3), (1, 4), (2, 3), (2, 4), (3, 4)}
    for previous in range(5):
        for new in range(5):
            assert should_save_evidence(previous, new) is ((previous, new) in rises), (previous, new)


def test_structure_has_no_numeric_bounds() -> None:
    fields = structure()
    assert set(fields) == {*HAZARDS, "confidence", "summary", "recommendation"}
    for field in fields.values():
        assert field["required"] is True
        assert set(field["selector"].get("number", {})) <= {"mode"}


def test_instructions() -> None:
    text = instructions(
        ["North view", "South view"],
        [SensorReading("Lab PM10", "31", "µg/m³", "pm10"), SensorReading("Door", "unavailable")],
        "it-IT",
        "electronics lab",
    )
    assert "1. North view\n2. South view" in text
    assert "written in Italian" in text and '"Nessuna azione necessaria"' in text
    assert "**Lab PM10**: 31 µg/m³ (reference: normal < 25" in text
    assert "electronics lab" in text
    assert "No environment sensors" in instructions(["A"], [], "en", None)
    assert language("de") == language("en")


# --------------------------------------------------------- decision engine

# Shape of the answer of a real action.
REAL_ANSWER = {
    "type": "score",
    "score": 1.0433,
    "normalized": 0.2608,
    "nearest_level": "Level one.",
    "legend": {"0": "a", "1": "b", "2": "c", "3": "d", "4": "e"},
    "probabilities": {"0": 0.0176, "1": 0.9402, "2": 0.0272, "3": 0.0111, "4": 0.0038},
    "confidence": 0.9253,
}


def test_decision_real_answer() -> None:
    result = parse_decision(decision(fire=REAL_ANSWER))
    assert result.levels == {"fire": 1, "smoke": 0, "flood": 0, "accident": 0, "other": 0}
    assert result.probabilities["fire"] == [0.0176, 0.9402, 0.0272, 0.0111, 0.0038]
    assert result.confidence == 8  # mean of 0.9253 and four 0.8


@pytest.mark.parametrize(
    ("probabilities", "level"),
    [
        ([1, 0, 0, 0, 0], 0),
        ([0.5, 0, 0, 0, 0.5], 4),  # split between none and critical: critical, not the average
        ([0.51, 0, 0, 0, 0.49], 0),
        ([0.2, 0.2, 0.2, 0.2, 0.2], 2),
        ([0.4, 0, 0.1, 0.2, 0.3], 3),
        ([0.2, 0.1, 0.1, 0.1, 0.5], 4),
        ([0, 0.9, 0.1, 0, 0], 1),
    ],
)
def test_decision_threshold(probabilities: list[float], level: int) -> None:
    assert decision_level(probabilities) == level


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "x",
        [1, 0, 0, 0, 0],
        {},
        {"0": 1},
        {"0": 1, "1": 0, "2": 0, "3": 0, "4": "x"},
        {"0": 1, "1": 0, "2": 0, "3": 0, "4": float("nan")},
        dict.fromkeys("01234", 0),
    ],
)
def test_decision_without_probabilities_uses_the_score(bad) -> None:
    for score, level in ((2.6, 3), (9, 4), (-1, 0)):
        result = parse_decision(decision(smoke={"score": score, "probabilities": bad, "confidence": 1}))
        assert result.levels["smoke"] == level
        assert "smoke" not in result.probabilities and "fire" in result.probabilities


def test_decision_clamps_probabilities() -> None:
    values = {0: -3, 1: 0, 2: 0, 3: 7, 4: 0}  # number keys are fine too
    result = parse_decision(decision(flood={"score": 0, "probabilities": values}))
    assert result.levels["flood"] == 3
    assert result.probabilities["flood"] == [0, 0, 0, 1, 0]


@pytest.mark.parametrize("score", [None, "high", True, float("nan"), float("inf")])
def test_decision_rejects_bad_scores(score) -> None:
    with pytest.raises(InvalidResponse, match=r"other\.score"):
        parse_decision(decision(other={"score": score, "probabilities": REAL_ANSWER["probabilities"]}))


@pytest.mark.parametrize("bad", [None, {}, {"answers": []}, {"answers": {}}, decision(fire=None)])
def test_decision_rejects_incomplete_answers(bad) -> None:
    with pytest.raises(InvalidResponse):
        parse_decision(bad)


@pytest.mark.parametrize(("value", "expected"), [(0, 1), (-5, 1), (1, 10), (7, 10), (0.64, 6), (None, 1)])
def test_decision_confidence(value, expected: int) -> None:
    answer = {"score": 0, "confidence": value}
    assert parse_decision(decision(**dict.fromkeys(HAZARDS, answer))).confidence == expected


def test_questions() -> None:
    asked = questions()
    assert tuple(asked) == HAZARDS
    for question in asked.values():
        assert question["type"] == "score"
        assert len(set(question["criteria"])) == 5
        assert "empty, dark or tidy" in question["criteria"][0]
        assert not any(char.isdigit() or char in "{}" for char in "".join(question["criteria"]))


# ------------------------------------------------------- separate text engine


def test_parse_scores_and_texts() -> None:
    scores = {key: SAFE[key] for key in SCORE_FIELDS}
    assert parse_scores(scores).confidence == 9
    assert parse_texts({"summary": "A", "recommendation": "none"}, NO_ACTION) == {
        "summary": "A",
        "recommendation": NO_ACTION,
        "action_required": False,
    }
    for bad in (None, {}, {"summary": "A"}, {"summary": " ", "recommendation": "B"}):
        with pytest.raises(InvalidResponse):
            parse_texts(bad, NO_ACTION)


def test_instructions_by_field() -> None:
    scores = instructions(["A"], [], "it", None, fields=SCORE_FIELDS)
    assert "**confidence**" in scores and "## Text fields" not in scores and "**summary**" not in scores
    levels = {"fire": 3, "smoke": 0, "flood": 0, "accident": 0, "other": 1}
    texts = instructions(["A"], [], "it", None, fields=TEXT_FIELDS, levels=levels)
    assert "- **fire**: 3 (high)" in texts and "- **other**: 1 (low)" in texts
    assert '"Nessuna azione necessaria"' in texts and "**confidence**" not in texts
    assert set(structure(SCORE_FIELDS)) == set(SCORE_FIELDS) and set(structure(TEXT_FIELDS)) == set(TEXT_FIELDS)


@pytest.mark.parametrize("language_code", ["en", "it"])
def test_report(language_code: str) -> None:
    for level in range(1, 5):
        for key in HAZARDS:
            result = notify_text.report(language_code, {**dict.fromkeys(HAZARDS, 0), key: level})
            name = notify_text.text(language_code, key)
            assert f"{name} {level}" in result["summary"] and "{" not in result["summary"]
            assert notify_text.text(language_code, f"level_{level}") in result["summary"]
            assert result["recommendation"] == notify_text.text(language_code, f"do_{key}")
            assert result["action_required"] is True
            assert max(len(result["summary"]), len(result["recommendation"])) <= 255
    clear = notify_text.report(language_code, dict.fromkeys(HAZARDS, 0))
    assert clear["summary"] == notify_text.text(language_code, "report_clear")
    assert clear["recommendation"] == language(language_code)[1]
    assert clear["action_required"] is False


def test_report_dominant_category() -> None:
    result = notify_text.report("en", {"fire": 1, "smoke": 0, "flood": 3, "accident": 3, "other": 0})
    assert result["summary"].startswith("Highest risk: flood, level 3 (high).")
    assert "accident 3" in result["summary"]


# ------------------------------------------------------------ custom prompt

SENSORS = [SensorReading("Workshop PM10", "31", "µg/m³", "pm10")]


def test_prefilled_custom_prompt_changes_nothing() -> None:
    for area in (None, "a workshop"):
        for sensors in ([], SENSORS):
            default = instructions(["A", "B"], sensors, "it", area)
            for rules in (default_rules(), f"\n{default_rules()}\n", "", None):
                assert instructions(["A", "B"], sensors, "it", area, rules=rules) == default


def test_custom_prompt_replaces_only_the_rules() -> None:
    text = instructions(
        ["A", "B"], SENSORS, "it", "a workshop", rules="Mine.\n\n[[sensors]]\n\n[[area]]\n\n[[views]]\n\nEnd."
    )
    assert text.startswith("Mine.") and "Core rules" not in text and "[[" not in text
    order = ["Mine.", "Workshop PM10", "| 4 | critical |", "a workshop", "2 camera view(s)", "End.", "## Output fields"]
    positions = [text.index(part) for part in order]
    assert positions == sorted(positions)
    assert '"Nessuna azione necessaria"' in text and "written in Italian" in text
    for field in structure():
        assert f"**{field}**" in text


def test_missing_placeholders_are_appended() -> None:
    text = instructions(["A", "B"], SENSORS, "en", "a workshop", rules="Mine.")
    order = ["Mine.", "1. A\n2. B", "a workshop", "Workshop PM10", "| 4 | critical |", "## Text fields"]
    positions = [text.index(part) for part in order]
    assert positions == sorted(positions)


@pytest.mark.parametrize("rules", ["X\n\n[[area]]\n\nY", "X\n\n[[area]]", "X\n[[area]]\nY", "X [[area]] Y", "X"])
def test_empty_area_leaves_no_blank_lines(rules: str) -> None:
    text = instructions(["A"], [], "en", "  ", rules=rules)
    assert "\n\n\n" not in text and "[[" not in text and "Area description" not in text


def test_unknown_placeholders() -> None:
    assert unknown_placeholders(default_rules()) == []
    assert unknown_placeholders("[[view]] [[views]] [[ area ]] [x] {y}") == ["[[view]]", "[[ area ]]"]


def test_placeholder_inside_a_value_is_not_replaced() -> None:
    assert "see [[sensors]] here" in instructions(["A"], [], "en", "see [[sensors]] here")


def test_decision_state() -> None:
    text = decision_state(["A", "B"], SENSORS, "a workshop")
    assert "1. A\n2. B" in text and "a workshop" in text and "Workshop PM10" in text
    assert "Evidence only" in text and "dark or tidy scene is not a hazard" in text
    custom = decision_state(["A", "B"], SENSORS, "a workshop", rules="Mine.")
    assert custom.startswith("Mine.") and "Evidence only" not in custom
    assert "1. A\n2. B" in custom and "a workshop" in custom and "Workshop PM10" in custom
    assert "dark or tidy scene is not a hazard" in custom


@pytest.mark.parametrize(
    ("level", "asked", "elapsed", "active", "failed", "due"),
    [
        (0, None, 999, True, False, False),  # nothing to explain
        (0, 4, 999, True, True, False),
        (1, None, 0, True, False, True),  # never called
        (2, 1, 0, True, False, True),  # rise
        (1, 1, 9, True, False, False),
        (1, 1, 10, True, False, True),
        (1, 1, 10, False, False, False),
        (1, 1, 30, False, False, True),
        (1, 4, 2, True, False, False),  # a fall waits
        (1, 1, 5, False, True, True),  # retry after a failure
        (4, 4, 1, False, False, True),
    ],
)
def test_texts_due(level: int, asked: int | None, elapsed: float, active: bool, failed: bool, due: bool) -> None:
    assert texts_due(level, asked, elapsed, active, failed) is due
