"""Shared numeric token parsing helpers for Fluent transcripts and .out files."""
from __future__ import annotations

import re

FLOAT_TOKEN = re.compile(
    r"^(?:[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|[+-]?(?:nan|inf|infinity)|[+-]?1\.#(?:qnan|snan|inf|ind))$",
    re.IGNORECASE,
)


def parse_float_token(token: str) -> float:
    low = token.lower()
    if "nan" in low or "ind" in low:
        return float("nan")
    if "inf" in low:
        return float("-inf") if low.startswith("-") else float("inf")
    return float(token)
