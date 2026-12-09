# SPDX-License-Identifier: GPL-3.0-or-later
"""The default prompt and structure are frozen: refactoring must not change a single byte."""

import json
from pathlib import Path

import pytest

from custom_components.hazard_analysis.prompt import SensorReading, instructions, structure

SNAPSHOTS = Path(__file__).parent / "snapshots"

CASES = {
    "instructions_full": (
        ["North view", "South view"],
        [
            SensorReading("Workshop PM10", "31", "µg/m³", "pm10"),
            SensorReading("Workshop leak", "off", None, "moisture"),
            SensorReading("Door", "unavailable"),
        ],
        "it-IT",
        " electronics lab ",
    ),
    "instructions_minimal": (["North view"], [], "en", None),
}


@pytest.mark.parametrize("name", CASES)
def test_default_instructions_snapshot(name: str) -> None:
    assert instructions(*CASES[name]).encode() == (SNAPSHOTS / f"{name}.txt").read_bytes()


def test_default_structure_snapshot() -> None:
    assert json.dumps(structure(), indent=1) + "\n" == (SNAPSHOTS / "structure.json").read_text(encoding="utf-8")
