"""Thin isolation layer for the provisional MCP SDK v2 Skills extension.

All imports and instantiation of ``mcp.extensions.skills`` are confined to this module
so future upstream SDK changes require updating only one file.
"""
from __future__ import annotations

import importlib.resources
import sys
from pathlib import Path
from typing import Any


def resolve_default_skills_root(
    *,
    bundled_root: Path | None = None,
    repo_root: Path | None = None,
) -> Path | None:
    """Resolve user skills directory: prefer wheel-bundled skills, fall back to repo ``skills/``."""
    if bundled_root is not None:
        if bundled_root.is_dir():
            return bundled_root
    else:
        try:
            bundled = Path(str(importlib.resources.files("omp_fluent_mcp").joinpath("_bundled_skills")))
            if bundled.is_dir():
                return bundled
        except (ModuleNotFoundError, TypeError, ValueError):
            pass

    repo_candidate = repo_root if repo_root is not None else Path(__file__).resolve().parents[2] / "skills"
    if repo_candidate.is_dir():
        return repo_candidate
    return None


def build_skills_extensions(skills_root: str | Path | None = None) -> list[Any]:
    """Build the ``extensions`` list for ``MCPServer`` using the provisional Skills extension.

    Logs a warning to ``stderr`` and returns an empty list if no skills directory can be resolved
    so operators can diagnose missing skills while the server still starts cleanly.
    """
    resolved = Path(skills_root).resolve() if skills_root is not None else resolve_default_skills_root()
    if resolved is None or not resolved.is_dir():
        print(
            f"[omp-fluent] WARNING: skills directory not found ({resolved}); "
            "starting MCPServer without the Skills extension.",
            file=sys.stderr,
        )
        return []

    from mcp.extensions.skills.server import Skills  # type: ignore[import-not-found]

    return [Skills(resolved)]
