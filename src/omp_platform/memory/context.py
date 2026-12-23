"""Resolve an explicit project or an anchored run. Never infer scope from the last request."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from ..security import resolve_confined_path
from ..store import RunStore
from .store import MemoryError, MemoryStore


@dataclass(frozen=True)
class MemoryContext:
    cards: MemoryStore
    spec: dict
    task: str
    project: str | None
    decision: str = ""


def open_memory(root: Path, *, project_dir: Path | None = None, run: RunStore | None = None,
                allowed_roots: Sequence[str | Path] | None = None,
                user_overlay: Path | None = None) -> MemoryContext:
    from omp_fluent_mcp.config import default_config_path
    from ..project.manager import validate_project_slug

    if project_dir is not None and run is not None:
        raise MemoryError("ambiguous_memory_scope", "Specify only one project or run")
    spec, task, slug, overlay = {}, "", None, None
    decision = ""
    if run is not None:
        run_dir = run.run_dir
        resolve_confined_path(run.db_path, [run_dir], must_exist=True)
        resolve_confined_path(run_dir / "input/spec-snapshot.json", [run_dir])
        integrity = run.verify_spec_snapshot_integrity()
        if not integrity["ok"]:
            raise MemoryError(integrity["error_code"], "Cannot use unverified run memory context")
        if not integrity["anchored"] and integrity.get("spec") is not None:
            raise MemoryError("missing_snapshot_anchor", "Unanchored run snapshot")
        decision = task = run.get_run_meta(flush_projections=False)["decision"]
        if integrity["anchored"]:
            if not run.get_kv("spec_snapshot_sha256"):
                raise MemoryError("missing_snapshot_anchor", "A frozen snapshot hash is required")
            spec = integrity["spec"]
            task = f"{task} {integrity.get('task_title') or ''}"
            if run_dir.parent.name == "runs" and integrity.get("input_manifest_sha256"):
                project_dir = run_dir.parent.parent
                if integrity.get("memory_project_slug") not in (None, project_dir.name):
                    raise MemoryError("project_mismatch", "Run belongs to a different memory namespace")
    if project_dir is not None:
        if allowed_roots is not None:
            project_dir = resolve_confined_path(project_dir, allowed_roots, must_exist=True)
        else:
            project_dir = project_dir.resolve(strict=True)
        slug = validate_project_slug(project_dir.name)
        overlay = resolve_confined_path(project_dir / "memory", [project_dir])
        if run is None:
            source = resolve_confined_path(project_dir / "project.json", [project_dir], must_exist=True)
            spec = json.loads(source.read_bytes())
            if not isinstance(spec, dict):
                raise MemoryError("invalid_memory_scope", "Invalid project specification")
            task = str(spec.get("title") or "")
        if spec.get("project_slug") not in (None, slug):
            raise MemoryError("project_mismatch", "Project name differs from the memory namespace")
    user = user_overlay if user_overlay is not None else default_config_path().parent / "memory"
    user = user.absolute()
    user = resolve_confined_path(user, [user.parent])
    cards = MemoryStore(root, user_overlay=user, project_overlay=overlay, project_slug=slug)
    return MemoryContext(cards, spec, task, slug, decision)
