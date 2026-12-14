"""Canonical offline Fluent transcript decoder & residual parser.

Single shared kernel used by ``omp_platform`` and thin CLI wrappers in
``scripts/parse_transcript.py`` so regexes and GBK/UTF-8 decoding are never
duplicated across layers. Residual rows come from
``evidence_checks.convergence.parse_residual_table`` so arbitrary equation
counts and Windows non-finite tokens are handled once.
"""
from __future__ import annotations

import math
import re
import sys
from pathlib import Path
from typing import Any

_SKILL_SCRIPTS = (
    Path(__file__).resolve().parents[1]
    / ".omp"
    / "skills"
    / "fluent-sim-flow"
    / "scripts"
)
if str(_SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SKILL_SCRIPTS))

from evidence_checks.convergence import (  # noqa: E402
    decode_transcript_bytes as _kernel_decode,
    parse_residual_table as _kernel_rows,
)

STANDARD_RESIDUAL_FIELDS = [
    "continuity",
    "x-velocity",
    "y-velocity",
    "z-velocity",
    "k",
    "epsilon",
]
TURB_CLIP_RE = re.compile(
    r"turbulent viscosity limited to viscosity ratio of ([\d.e+]+) in (\d+) cells"
)


def decode_transcript_bytes(raw: bytes, *, preferred: str = "gbk") -> tuple[str, str]:
    """Decode Fluent transcript bytes through the shared kernel decoder."""
    if preferred.lower() not in {"gbk", "mbcs"}:
        try:
            return raw.decode(preferred), preferred
        except (UnicodeDecodeError, LookupError):
            pass
    return _kernel_decode(raw)


def _read_text(path: str | Path) -> str:
    return decode_transcript_bytes(Path(path).expanduser().read_bytes())[0]


def parse_residual_rows(path: str | Path) -> tuple[list[str], list[dict[str, Any]]]:
    """Return header columns and deduped rows from the shared kernel parser."""
    columns, rows, _ = _kernel_rows(_read_text(path))
    return columns, rows


def parse_residual_table(
    path: Path,
) -> tuple[list[dict[str, Any]], list[tuple[float, int]]] | None:
    """Extract arbitrary-column residual rows and viscosity clipping events."""
    text = _read_text(path)
    columns, rows, _ = _kernel_rows(text)
    if not columns:
        return None
    clips = [(float(a), int(b)) for a, b in TURB_CLIP_RE.findall(text)]
    return rows, clips


def _finite_value(row: dict[str, Any], field: str) -> float | None:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def summarise_residuals(
    rows: list[dict[str, Any]],
    clips: list[tuple[float, int]],
) -> dict[str, Any]:
    """Summarize parsed residual history for G4 convergence gates."""
    tail = rows[-50:] if len(rows) >= 50 else rows
    summary: dict[str, Any] = {
        "iterations_parsed": len(rows),
        "final": rows[-1] if rows else None,
        "turbulence_clipping_events": len(clips),
        "max_clipped_cells": max((c for _, c in clips), default=0),
    }
    for field in STANDARD_RESIDUAL_FIELDS:
        series = [value for row in tail if (value := _finite_value(row, field)) is not None]
        summary[f"{field}_min_last50"] = min(series) if series else None
        summary[f"{field}_non_increasing_last50"] = (
            all(series[i] <= series[i - 1] * 1.05 for i in range(1, len(series)))
            if len(series) > 1
            else None
        )
    final = rows[-1] if rows else {}
    continuity = _finite_value(final, "continuity")
    summary["continuity_below_1e-3"] = bool(continuity is not None and continuity < 1e-3)
    summary["all_fields_below_1e-3"] = all(
        (value := _finite_value(final, field)) is not None and value < 1e-3
        for field in STANDARD_RESIDUAL_FIELDS
    )
    return summary
