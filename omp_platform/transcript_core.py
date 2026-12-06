"""Canonical offline Fluent transcript decoder & residual parser.

Single shared kernel used by ``omp_platform`` and thin CLI wrappers in
``scripts/parse_transcript.py`` so regexes and GBK/UTF-8 decoding are never
duplicated across layers.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

STANDARD_RESIDUAL_FIELDS = [
    "continuity",
    "x-velocity",
    "y-velocity",
    "z-velocity",
    "k",
    "epsilon",
]
RESIDUAL_HEADER_RE = re.compile(r"^\s*iter\s+continuity\s+x-velocity", re.M)
RESIDUAL_ROW_RE = re.compile(
    r"^\s*(\d+)\s+" + r"\s+".join([r"([-+0-9.]+e[-+]\d+)"] * 6) + r"\s",
    re.M,
)
TURB_CLIP_RE = re.compile(
    r"turbulent viscosity limited to viscosity ratio of ([\d.e+]+) in (\d+) cells"
)


def decode_transcript_bytes(raw: bytes, *, preferred: str = "gbk") -> tuple[str, str]:
    """Decode Fluent transcript bytes cleanly (UTF-8 / GBK / latin-1 fallback)."""
    order = ["utf-8", preferred] if preferred.lower() != "utf-8" else ["utf-8", "gbk"]
    for enc in order:
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace"), "latin-1"


def parse_residual_table(
    path: Path,
) -> tuple[list[dict[str, Any]], list[tuple[float, int]]] | None:
    """Extract standard 6-equation residual rows and viscosity clipping events."""
    text = path.read_bytes().decode("latin-1")
    if not RESIDUAL_HEADER_RE.search(text):
        return None
    rows: list[dict[str, Any]] = []
    for match in RESIDUAL_ROW_RE.finditer(text):
        iteration = int(match.group(1))
        values = [float(match.group(i)) for i in range(2, 8)]
        rows.append(dict(iteration=iteration, **dict(zip(STANDARD_RESIDUAL_FIELDS, values))))
    clips = [(float(a), int(b)) for a, b in TURB_CLIP_RE.findall(text)]
    return rows, clips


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
        series = [row[field] for row in tail]
        summary[f"{field}_min_last50"] = min(series) if series else None
        summary[f"{field}_non_increasing_last50"] = (
            all(series[i] <= series[i - 1] * 1.05 for i in range(1, len(series)))
            if len(series) > 1
            else None
        )
    final = rows[-1] if rows else {}
    summary["continuity_below_1e-3"] = bool(final.get("continuity", 1) < 1e-3)
    summary["all_fields_below_1e-3"] = all(final.get(f, 1) < 1e-3 for f in STANDARD_RESIDUAL_FIELDS)
    return summary
