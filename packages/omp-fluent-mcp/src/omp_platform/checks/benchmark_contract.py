"""Frozen P1-4 benchmark contract. This module does not launch a solver."""
from __future__ import annotations

from typing import Any


def frozen_benchmark() -> dict[str, Any]:
    """n is 3 until a run contract names another count. Solver authorization is off."""
    return {
        "id": "p1-4-small-benchmark",
        "n": 3,
        "cases": [
            {"id": "poiseuille", "reference": "analytical"},
            {"id": "backward-facing-step", "reference": "published"},
        ],
        "metrics": [
            "completion_rate",
            "gate_success_rate",
            "false_success_rate",
            "correction_rounds",
            "wall_clock_s",
            "human_interventions",
        ],
        "solver_authorized": False,
    }
