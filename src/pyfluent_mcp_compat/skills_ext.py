"""Thin isolation layer for the provisional MCP SDK v2 Skills extension.

All imports and instantiation of ``mcp.extensions.skills`` are confined to this module
so future upstream SDK changes require updating only one file.
"""
from __future__ import annotations

import importlib.resources
import re
import stat
import sys
from pathlib import Path
from typing import Any

from omp_platform.security import PathSecurityError, resolve_confined_path

PUBLIC_SKILLS = frozenset({"ansys-license-recovery", "fluent-data-offline", "fluent-sim-flow", "journal-figure"})
_REFERENCE = re.compile(rb"\]\((references/[a-z0-9][a-z0-9-]*\.md)(?:#[^\s)]+)?\)")


def _read_resource(root: Path, relative: str) -> bytes | None:
    try:
        # Include the skills root itself in the check for links and junctions.
        path = resolve_confined_path(root / relative, [root.parent], must_exist=True)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PathSecurityError("Not an unaliased regular file")
        return path.read_bytes()
    except (OSError, PathSecurityError) as exc:
        print(f"[omp-fluent] WARNING: skipping skill resource {relative} ({type(exc).__name__})", file=sys.stderr)
        return None


def public_skill_files(root: Path) -> dict[str, bytes]:
    """Publish only the entry points and their direct, skill-local Markdown references."""
    root = root.absolute()
    files = {}
    for name in sorted(PUBLIC_SKILLS):
        entry = f"{name}/SKILL.md"
        document = _read_resource(root, entry)
        if document is None:
            continue
        files[entry] = document
        for link in sorted(set(_REFERENCE.findall(document))):
            relative = f"{name}/{link.decode('ascii')}"
            content = _read_resource(root, relative)
            if content is not None:
                files[relative] = content
    return files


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

    if repo_root is None:
        source = Path(__file__).resolve().parents[1]
        if source.name != "src" or not (source.parent / "pyproject.toml").is_file():
            return None
        repo_root = source.parent / "skills"
    return repo_root if repo_root.is_dir() else None


def build_skills_extensions(skills_root: str | Path | None = None) -> list[Any]:
    """Build the ``extensions`` list for ``MCPServer`` using the provisional Skills extension.

    Logs a warning to ``stderr`` and returns an empty list if no skills directory can be resolved
    so operators can diagnose missing skills while the server still starts cleanly.
    """
    resolved = Path(skills_root) if skills_root is not None else resolve_default_skills_root()
    if resolved is None or not resolved.is_dir():
        print(
            f"[omp-fluent] WARNING: skills directory not found ({resolved}); "
            "starting MCPServer without the Skills extension.",
            file=sys.stderr,
        )
        return []

    from mcp.extensions.skills.server import Skills  # type: ignore[import-not-found]

    # Passing a directory lets the SDK recursively expose unrelated files even
    # to legacy clients via resources/list and resources/read.
    files = public_skill_files(resolved)
    return [Skills(files)] if files else []
