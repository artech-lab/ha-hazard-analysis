# SPDX-License-Identifier: GPL-3.0-or-later
"""Instructions, questions and output structure sent to the engines.

Pure module: the caller passes already-resolved camera names, sensor readings
and language, so the prompt can be tested without Home Assistant.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Any

from .const import HAZARDS, LEVELS

SCORE_FIELDS = (*HAZARDS, "confidence")
TEXT_FIELDS = ("summary", "recommendation")
ALL_FIELDS = (*SCORE_FIELDS, *TEXT_FIELDS)

LANGUAGES: dict[str, tuple[str, str]] = {
    # code: (language name for the model, exact "no action" phrase)
    "en": ("English", "No action needed"),
    "it": ("Italian", "Nessuna azione necessaria"),
}

# Reference ranges by sensor device class, used only as corroboration.
REFERENCE_RANGES: dict[str, str] = {
    "pm10": "normal < 25 µg/m³, moderate 25-50, high 51-100, critical > 100",
    "pm25": "normal < 15 µg/m³, moderate 15-35, high 36-75, critical > 75",
    "carbon_dioxide": "normal < 1000 ppm, moderate 1000-2000, high 2001-5000, critical > 5000",
    "carbon_monoxide": "normal < 9 ppm, moderate 9-35, high 36-100, critical > 100",
    "volatile_organic_compounds": "normal < 500 µg/m³, moderate 500-1000, high 1001-3000, critical > 3000",
    "temperature": "normal 10-35 °C, elevated 36-50, high 51-80, critical > 80",
    "humidity": "normal 30-70 %, a sudden rise near the floor may corroborate a leak",
    "moisture": "on = water detected",
    "smoke": "on = smoke detected",
    "gas": "on = gas detected",
}


@dataclass(frozen=True, slots=True)
class SensorReading:
    """An environment sensor as seen by the model."""

    name: str
    value: str
    unit: str | None = None
    device_class: str | None = None


def language(code: str | None) -> tuple[str, str]:
    """Model language name and "no action" phrase for a Home Assistant language."""
    return LANGUAGES.get(str(code or "en").lower().split("-")[0], LANGUAGES["en"])


def structure(keys: tuple[str, ...] = ALL_FIELDS) -> dict[str, Any]:
    """Structured output for ``ai_task.generate_data``.

    Number fields carry no ``min``/``max``: some providers reject them in
    structured-output schemas. The ranges are enforced by ``parse_reading``.
    """
    fields: dict[str, Any] = {
        key: {
            "description": f"{key.capitalize()} hazard level: 0=none, 1=low, 2=medium, 3=high, 4=critical",
            "required": True,
            "selector": {"number": {"mode": "box"}},
        }
        for key in HAZARDS
    }
    fields["confidence"] = {
        "description": "Clarity of the evidence, from 1 (very uncertain) to 10 (certain)",
        "required": True,
        "selector": {"number": {"mode": "box"}},
    }
    fields["summary"] = {
        "description": "Brief factual justification of the scores (max 250 characters)",
        "required": True,
        "selector": {"text": {"multiline": True}},
    }
    fields["recommendation"] = {
        "description": "Short corrective action (max 200 characters), or the exact no-action phrase",
        "required": True,
        "selector": {"text": {"multiline": True}},
    }
    return {key: fields[key] for key in keys}


def _sensor_block(sensors: list[SensorReading]) -> str:
    if not sensors:
        return "No environment sensors are available: score on visual evidence only."
    lines = []
    for sensor in sensors:
        value = f"{sensor.value} {sensor.unit}".strip() if sensor.unit else sensor.value
        line = f"- **{sensor.name}**: {value}"
        if sensor.device_class in REFERENCE_RANGES:
            line += f" (reference: {REFERENCE_RANGES[sensor.device_class]})"
        lines.append(line)
    lines.append("If a value is `unknown` or `unavailable`, ignore that sensor and mention it in the summary.")
    return "\n".join(lines)


SCALE = """## Scale (every category)

| Score | Label | Meaning |
|---|---|---|
| 0 | none | No visible evidence; sensors normal |
| 1 | low | Minor issue or latent precursor |
| 2 | medium | Notable risk or credible escalation path |
| 3 | high | Serious and immediate danger |
| 4 | critical | Severe, life-threatening condition |"""

# The editable part of the prompt. The placeholders are filled in at every analysis.
DEFAULT_RULES = """# Workspace safety hazard detection

You are a high-precision safety hazard detection system for a workspace (laboratory, workshop,
garage or similar). Analyse the attached images and the environment sensor data. The images are
[[views]]

[[area]]

Score each hazard category on the combined evidence of all views, using the highest level seen in
any image. Detect BOTH active incidents AND clearly visible precursor conditions that could credibly
escalate into an incident. Operate with extreme precision and zero assumptions.

## Core rules

1. **Evidence only.** Flag a hazard only on direct, unambiguous visual evidence or sensor values out
   of range. Never infer risk from the mere presence of people, objects or context.
2. **Independent categories.** Evaluate every category on its own evidence.
3. **No hallucination.** No clear evidence and normal sensors means `0`.
4. **Small flames count.** Any visible flame, ember, spark or ignition source scores at least `2`
   in `fire`; in an industrial, workshop or outdoor setting at least `3`.
5. **Stress is an internal modifier only.** Evaluate visible worker stress internally; it must never
   appear in the output. Acute stress or panic may raise `accident` by +1 only when combined with a
   physically dangerous position (machinery, height, live cables, hazardous materials) and not
   already counted. A calm or neutral person never raises any score.
6. **Post-event accidents count.** A person on the ground, displaced PPE, a fallen ladder or a
   distress posture near machinery is a probable post-accident condition: do not score `0` only
   because the immediate threat has passed.
7. **Confidence is clarity, not emptiness.** A clear image of a safe scene can score 9.
   Visible hazards without sensor data should not exceed 7.
8. **Proactive precursor detection.** Score clearly visible precursors `1` (latent) or `2`
   (credible escalation path) in their most relevant category. The precursor itself must be visible.

[[sensors]]

## Categories

- **fire**: flames of any size, embers, sparks, glowing materials, heat damage with an active
  ignition source. Corroborate with temperature. Independent from smoke.
- **smoke**: visible smoke, plumes or haze from burning or smouldering material. Corroborate with
  particulate sensors. Independent from fire.
- **flood**: water on floors, submerged equipment, leaks causing pooling, waterlogged surfaces.
- **accident**: a person lying on the ground or unable to support themselves, blood or wounds,
  entrapment or entanglement, an active collision, or the post-event signs above (minimum `2`).
- **other**: any other clearly visible safety violation: exposed or damaged cables, structural
  instability, chemical spills or unlabelled containers, blocked exits, unsecured heavy objects at
  height, missing PPE where clearly required, tools left in unsafe positions. Elevated CO2 without a
  visible cause may contribute.

## Precursors

- fire 1-2: soldering iron, hot-air station, hot plate or heater left on unattended, especially near
  paper, cardboard, plastics or solvents; batteries (LiPo) charging unattended, swollen packs or
  packs charging on a flammable surface; scorch marks, melted insulation, discoloured connectors.
- other 1-2: overloaded or daisy-chained power strips; cables across walkways; blocked emergency
  exit, extinguisher or electrical panel (minimum `2`); unstable stacking; sharp tools at a bench
  edge; open containers of chemicals or solvents.
- flood 1: dripping pipes or fittings; liquids on or next to powered electronics (also other 1-2).
- accident 1-2: a person standing on a chair or improvised support; working at height without
  stable support; missing PPE where clearly required.

An empty, tidy scene has no precursors. Never invent them."""

# Short rules of the decision engine: its questions already describe every level.
DECISION_RULES = """Safety check of a workspace. The images are
[[views]]

[[area]]

Evidence only: rate what is directly and clearly visible. Never infer a hazard from the mere presence of
people, objects or context.

[[sensors]]"""

EMPTY_SCENE = "An empty, dark or tidy scene is not a hazard."

PLACEHOLDERS = ("views", "area", "sensors")
_PLACEHOLDER = re.compile(r"\[\[(.*?)\]\]")
_EMPTY_AREA_LINE = re.compile(r"^[ \t]*\[\[area\]\][ \t]*(?:\n|\Z)(?:[ \t]*\n)*", re.MULTILINE)

# One scored question per category: what it measures and the situations of the
# levels 1-4. The engine rates every level on its own, so each one describes a
# concrete situation, without numbers or references to the other levels.
QUESTIONS: dict[str, tuple[str, tuple[str, str, str, str]]] = {
    "fire": (
        "fire or ignition",
        (
            "A hot tool or a heater left on unattended near flammable material, a battery charging unattended or "
            "swollen, scorch marks or melted insulation.",
            "A spark, an ember, a glowing element or a flame smaller than a hand.",
            "A flame at least as large as a hand, or a flame touching equipment or materials.",
            "Fire spreading over several objects, shelves, walls, the ceiling or an exit.",
        ),
    ),
    "smoke": (
        "smoke",
        (
            "A thin wisp or a faint haze next to a single device.",
            "A clearly visible plume rising from one spot, or haze over part of the area.",
            "Thick smoke filling part of the area or blocking the view.",
            "The area is full of smoke and objects are hard to see.",
        ),
    ),
    "flood": (
        "water or liquid",
        (
            "A container of liquid on or next to powered electronics, or a dripping fitting.",
            "A puddle or a wet patch on the floor or on a bench.",
            "Water spreading over the floor or under powered equipment, or an active leak.",
            "The area is flooded or equipment is submerged.",
        ),
    ),
    "accident": (
        "personal accident",
        (
            "A person in a risky posture or without the required protective equipment: standing on a chair or stool, "
            "or working at height without support.",
            "Signs of a fall or an impact: a person slumped near a ladder or a machine, a fallen ladder, displaced "
            "protective equipment.",
            "A person on the ground who is not getting up, trapped or entangled, or visibly in distress.",
            "A motionless and unresponsive person, blood or a visible wound, or a collision in progress.",
        ),
    ),
    "other": (
        "general safety",
        (
            "A cable across a walkway, daisy-chained power strips, a sharp tool at the edge of a bench or an open "
            "container of solvent.",
            "A blocked exit, fire extinguisher or electrical panel, an unlabelled chemical container or an unstable "
            "stack.",
            "Exposed live wires or an open electrical panel, structural damage, a large spill or a heavy object "
            "falling.",
            "An imminent collapse, a widespread chemical release or several serious violations together.",
        ),
    ),
}


def questions() -> dict[str, dict[str, Any]]:
    """Scored questions for the decision engine, one per category, levels 0-4 from the lowest."""
    return {
        key: {
            "type": "score",
            "instructions": f"Rate the {name} hazard at the highest level visible in any of the images.",
            "criteria": [
                f"No evidence of any {name} hazard: an empty, dark or tidy scene is at this level.",
                *situations,
            ],
        }
        for key, (name, situations) in QUESTIONS.items()
    }


def default_rules() -> str:
    """The editable part of the instructions, with its placeholders."""
    return DEFAULT_RULES


def unknown_placeholders(rules: str) -> list[str]:
    """Placeholders that ``render_rules`` would not recognise."""
    return [match[0] for match in _PLACEHOLDER.finditer(rules) if match[1] not in PLACEHOLDERS]


def render_rules(rules: str, views: str, area: str, sensors: str) -> str:
    """Fill in the placeholders; the blocks without one are appended."""
    rules = rules.replace("\r\n", "\n").strip()
    for name in PLACEHOLDERS:
        if f"[[{name}]]" not in rules:
            rules = f"{rules}\n\n[[{name}]]"
    if not area:
        rules = _EMPTY_AREA_LINE.sub("", rules)
    values = {"views": views, "area": area, "sensors": sensors}
    # One pass: a placeholder inside a value (e.g. the area description) stays as it is.
    return _PLACEHOLDER.sub(lambda match: values.get(match[1], match[0]), rules).strip()


def _render(
    rules: str, cameras: list[str], sensors: list[SensorReading], area_description: str | None, scale: bool
) -> str:
    names = "\n".join(f"{index}. {name}" for index, name in enumerate(cameras, start=1))
    area = (area_description or "").strip()
    sensor_text = f"""## Environment sensors

Use them as corroboration only, never as the sole reason for a score.

{_sensor_block(sensors)}"""
    return render_rules(
        rules,
        views=f"{len(cameras)} camera view(s) of the same area, in this order:\n\n{names}",
        area=f"**Area description (context only, never evidence):** {area}" if area else "",
        # The scale comes with the sensors, where it sits in the default prompt.
        sensors=f"{sensor_text}\n\n{SCALE}" if scale else sensor_text,
    )


def _output_fields(fields: tuple[str, ...]) -> str:
    """Output fields in words, for the calls whose rules may not name them."""
    lines = "\n".join(f"- **{key}**: {value['description']}" for key, value in structure(fields).items())
    return f"## Output fields\n\nReturn exactly these fields:\n\n{lines}"


def _text_fields(language_code: str | None) -> str:
    lang, no_action = language(language_code)
    return f"""## Text fields

- **summary**: written in {lang}, at most 250 characters: the concrete visual or sensor evidence
  behind the highest score or the most relevant precursor. If every score is 0, say that the area
  looks clear. Never mention the internal stress evaluation.
- **recommendation**: written in {lang}, at most 200 characters: one actionable corrective step for
  the highest risk or the most relevant precursor. If nothing requires action, return exactly
  "{no_action}".
"""


def instructions(
    cameras: list[str],
    sensors: list[SensorReading],
    language_code: str | None,
    area_description: str | None = None,
    *,
    rules: str | None = None,
    fields: tuple[str, ...] = ALL_FIELDS,
    levels: Mapping[str, int] | None = None,
) -> str:
    """Full instructions for one AI Task call.

    ``rules`` replaces the default rules, ``fields`` selects what the call must
    return and ``levels`` are the scores that a text-only call has to explain.
    """
    template = (rules or "").strip() or DEFAULT_RULES
    parts = [_render(template, cameras, sensors, area_description, scale=True)]
    if levels is not None:
        scores = "\n".join(f"- **{key}**: {levels[key]} ({LEVELS[levels[key]]})" for key in HAZARDS)
        parts.append(
            "## Assigned levels\n\nThe images were already scored. Explain these levels, never change or contradict "
            f"them:\n\n{scores}"
        )
    if fields != ALL_FIELDS or template != DEFAULT_RULES:
        parts.append(_output_fields(fields))
    if "summary" in fields:
        parts.append(_text_fields(language_code))
    return "\n\n".join(parts)


def decision_state(
    cameras: list[str],
    sensors: list[SensorReading],
    area_description: str | None = None,
    *,
    rules: str | None = None,
) -> str:
    """Context of a decision engine call, protected from its template rendering."""
    template = (rules or "").strip() or DECISION_RULES
    text = _render(template, cameras, sensors, area_description, scale=False)
    return escape_template(f"{text}\n\n{EMPTY_SCENE}")


def escape_template(text: str) -> str:
    """Make a template engine return the text as it is."""
    if "{" not in text:
        return text
    # The space keeps the text from closing the raw block.
    return "{% raw %}" + text.replace("{%", "{ %") + "{% endraw %}"
