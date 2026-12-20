"""Portable project input resolver for paired Fluent Case/Data files."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ._primitives import sha256_file


def _load_project(project_dir_or_json: str | Path) -> tuple[Path, dict[str, Any]]:
    target = Path(project_dir_or_json).expanduser().resolve()
    if target.is_dir():
        project_root = target
        manifest = target / "project.json"
    else:
        project_root = target.parent
        manifest = target
    if not manifest.is_file():
        raise FileNotFoundError(f"project.json not found: {manifest}")
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("inputs"), list):
        raise ValueError(f"invalid project manifest schema: {manifest}")
    return project_root, doc


def resolve_case_pair(
    project_dir_or_json: str | Path,
    pair_id: str,
    *,
    verify_sha256: bool = True,
) -> dict[str, Any]:
    """Resolve and verify one paired ``.cas.h5`` / ``.dat.h5`` entry from ``project.json``."""
    project_root, doc = _load_project(project_dir_or_json)
    matched = [
        item
        for item in doc["inputs"]
        if isinstance(item, dict) and item.get("pair_id") == pair_id
    ]
    by_role: dict[str, dict[str, Any]] = {}
    for item in matched:
        role = str(item.get("role") or "")
        if role in {"case", "data"}:
            if role in by_role:
                raise ValueError(f"duplicate {role!r} input for pair_id={pair_id!r}")
            by_role[role] = item
    if set(by_role) != {"case", "data"}:
        raise ValueError(
            f"pair_id={pair_id!r} must declare exactly one case and one data input; found {sorted(by_role)}"
        )
    resolved: dict[str, dict[str, Any]] = {}
    for role in ("case", "data"):
        entry = by_role[role]
        raw_path = Path(str(entry["path"]))
        full_path = raw_path if raw_path.is_absolute() else (project_root / raw_path)
        full_path = full_path.resolve()
        if not full_path.is_file():
            raise FileNotFoundError(f"declared {role} input missing: {full_path}")
        actual_sha = sha256_file(full_path) if verify_sha256 else None
        expected_sha = entry.get("sha256")
        if verify_sha256 and expected_sha and actual_sha != str(expected_sha):
            raise ValueError(
                f"SHA-256 mismatch for {role} ({pair_id!r}): expected {expected_sha}, got {actual_sha}"
            )
        resolved[role] = {
            "id": entry.get("id"),
            "path": str(full_path),
            "size_bytes": full_path.stat().st_size,
            "sha256": actual_sha or expected_sha,
            "read_only": bool(entry.get("read_only", True)),
        }
    return {
        "project_id": doc.get("project_id"),
        "pair_id": pair_id,
        "case": resolved["case"],
        "data": resolved["data"],
    }
