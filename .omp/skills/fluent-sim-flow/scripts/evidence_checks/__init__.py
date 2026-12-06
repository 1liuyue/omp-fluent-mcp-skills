"""Shared evidence-check constants and pure validation helpers."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

GATE_EVIDENCE_HINTS = {
    "baseline_audit": "derived/baseline.json",
    "convergence": "derived/convergence_check.json",
    "conservation": "derived/fluxes.json",
    "mesh": "derived/mesh.json",
    "wall_resolution": "derived/wall_resolution.json",
    "resource_capacity": "resource_status.json",
    "figure_table_integrity": "outputs.json",
}
_UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|z|[+-]\d{2}:?\d{2})$")


def _is_absolute_path(value: str) -> bool:
    return bool(Path(value).is_absolute() or re.match(r"^[A-Za-z]:[\\/]", value) or value.startswith("\\\\"))


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant {value!r}")


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not _UTC_PATTERN.match(value.strip()):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    elif re.search(r"[+-]\d{4}$", text):
        text = text[:-5] + text[-5:-2] + ":" + text[-2:]
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None
