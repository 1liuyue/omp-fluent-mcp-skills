"""Shared markdown section and table parsing for skill scripts."""
from __future__ import annotations

import re
from typing import Any

_SEPARATOR = re.compile(r":?-{3,}:?")


def parse_sections(text: str) -> dict[str, list[str]]:
    """Return a mapping of section heading → body lines."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return sections


def section_lines(
    sections: dict[str, list[str]], prefix: str, source: str = ""
) -> list[str]:
    """Return body lines for the unique section whose heading starts with *prefix*.

    Raises ``ValueError`` if zero or multiple sections match.
    """
    matches = [name for name in sections if name.lower().startswith(prefix.lower())]
    if len(matches) != 1:
        raise ValueError(
            f"{source}: expected one '## {prefix}' section, found {matches or 'none'}"
        )
    return sections[matches[0]]


def section(text: str, prefix: str) -> list[str]:
    """Return body lines of the first section whose heading starts with *prefix*."""
    lines: list[str] = []
    active = False
    for line in text.splitlines():
        if line.startswith("## "):
            active = line[3:].strip().lower().startswith(prefix.lower())
            continue
        if active:
            lines.append(line)
    return lines


def parse_table(
    lines: list[str], columns: tuple[str, ...], source: str = ""
) -> list[dict[str, str]]:
    """Parse a markdown table from *lines* into a list of row dicts.

    Raises ``ValueError`` on structural problems (missing header, missing
    columns, mismatched row width, no table found).
    """
    header: list[str] | None = None
    rows: list[dict[str, str]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(_SEPARATOR.fullmatch(cell) for cell in cells if cell):
            continue
        if header is None:
            header = [cell.lower() for cell in cells]
            missing = [name for name in columns if name not in header]
            if missing:
                raise ValueError(
                    f"{source}: table header lacks columns {missing}; found {header}"
                )
            continue
        if len(cells) != len(header):
            raise ValueError(
                f"{source}: table row has {len(cells)} cells but header has {len(header)}"
            )
        rows.append(dict(zip(header, cells)))
    if header is None:
        raise ValueError(f"{source}: no table found under the expected section")
    return rows


def strip_cell(value: str) -> str:
    """Strip whitespace and surrounding backticks from a table cell."""
    return value.strip().strip("`").strip()
