"""Canonical SI/engineering unit aliases shared across MCP adapters and workers."""
from __future__ import annotations

from typing import Any

# Unit names can alias symbols; SI symbols themselves are case-sensitive.
UNIT_ALIASES: dict[str, str] = {
    "pascal": "Pa",
    "pascals": "Pa",
    "pascal(s)": "Pa",
    "-": "dimensionless",
    "1": "dimensionless",
    "none": "dimensionless",
    "dimensionless": "dimensionless",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "sec": "s",
    "second": "s",
    "seconds": "s",
    "kelvin": "K",
    "degree": "deg",
    "degrees": "deg",
}


def canonical_unit(value: Any) -> str | None:
    """Return canonical unit symbol or None if value is empty/non-string."""
    if not isinstance(value, str) or not (text := value.strip()):
        return None
    return UNIT_ALIASES.get(text.lower(), text)
