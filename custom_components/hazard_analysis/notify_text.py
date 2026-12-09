# SPDX-License-Identifier: GPL-3.0-or-later
"""Texts written by the integration, English and Italian: alerts and analysis reports.

Home Assistant translation files have no section for free-form notification
texts, so they live here; a test checks that both languages have the same keys.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .prompt import language as prompt_language

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "critical_title": "🚨 Critical hazard: {name}",
        "high_title": "⚠️ High hazard: {name}",
        "clear_title": "✅ Hazard cleared: {name}",
        "clear_message": "Risk is back below the alert level.",
        "action": "Action: {text}",
        "fire": "fire",
        "smoke": "smoke",
        "flood": "flood",
        "accident": "accident",
        "other": "other",
        "report": "Highest risk: {name}, level {level} ({label}). All levels: {levels}.",
        "report_clear": "The area looks clear.",
        "level_0": "none",
        "level_1": "low",
        "level_2": "medium",
        "level_3": "high",
        "level_4": "critical",
        "do_fire": "Check the heat source, switch it off if it is safe and keep flammable material away.",
        "do_smoke": "Find the source of the smoke, cut its power and ventilate the area.",
        "do_flood": "Find and stop the water leak and cut the power to nearby equipment.",
        "do_accident": "Check on the person at once and call for help if needed.",
        "do_other": "Inspect the area and remove the hazard.",
    },
    "it": {
        "critical_title": "🚨 Rischio critico: {name}",
        "high_title": "⚠️ Rischio alto: {name}",
        "clear_title": "✅ Rischio rientrato: {name}",
        "clear_message": "Il rischio è tornato sotto la soglia di allarme.",
        "action": "Azione: {text}",
        "fire": "incendio",
        "smoke": "fumo",
        "flood": "allagamento",
        "accident": "incidente",
        "other": "altro",
        "report": "Rischio principale: {name}, livello {level} ({label}). Tutti i livelli: {levels}.",
        "report_clear": "L'area appare libera.",
        "level_0": "nessuno",
        "level_1": "basso",
        "level_2": "moderato",
        "level_3": "alto",
        "level_4": "critico",
        "do_fire": "Controlla la sorgente di calore, spegnila se è sicuro e allontana i materiali infiammabili.",
        "do_smoke": "Individua la sorgente del fumo, togli l'alimentazione e arieggia l'area.",
        "do_flood": "Individua e ferma la perdita d'acqua e togli corrente alle apparecchiature vicine.",
        "do_accident": "Verifica subito le condizioni della persona e, se serve, chiama i soccorsi.",
        "do_other": "Ispeziona l'area ed elimina il pericolo.",
    },
}


def text(language: str | None, key: str, **values: str) -> str:
    """Localized text, English as fallback."""
    table = STRINGS.get(str(language or "en").lower().split("-")[0], STRINGS["en"])
    return table.get(key, STRINGS["en"][key]).format(**values)


def report(language: str | None, levels: Mapping[str, int]) -> dict[str, Any]:
    """Summary and recommendation from the levels alone, when no AI engine writes them."""
    worst = max(levels, key=lambda key: levels[key])
    level = levels[worst]
    if level == 0:
        return {
            "summary": text(language, "report_clear"),
            "recommendation": prompt_language(language)[1],
            "action_required": False,
        }
    return {
        "summary": text(
            language,
            "report",
            name=text(language, worst),
            level=str(level),
            label=text(language, f"level_{level}"),
            levels=", ".join(f"{text(language, key)} {value}" for key, value in levels.items()),
        ),
        "recommendation": text(language, f"do_{worst}"),
        "action_required": True,
    }
