"""Canonical platform bridge to the portable evidence-gate engine.

Exposes ``load_evidence_module(name)`` and direct helpers so ``omp_platform``
and ``mcp-compat`` can invoke ``validate_run``, ``init_run``, ``gate_table``,
``review_archive``, ``build_report``, ``figure_qc``, and ``diagnose_transcript``
through one stable package path without hardcoding ``.omp/skills/`` lookups.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_SKILL_SCRIPTS = (
    Path(__file__).resolve().parents[2]
    / ".omp"
    / "skills"
    / "fluent-sim-flow"
    / "scripts"
)
_CACHE: dict[str, Any] = {}


def load_evidence_module(module_name: str) -> Any:
    """Import and cache a module from the portable fluent-sim-flow evidence engine."""
    if module_name in _CACHE:
        return _CACHE[module_name]
    if str(_SKILL_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SKILL_SCRIPTS))
    target = _SKILL_SCRIPTS / f"{module_name}.py"
    if not target.is_file():
        raise FileNotFoundError(f"evidence module not found: {target}")
    spec = importlib.util.spec_from_file_location(f"omp_evidence_{module_name}", target)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load evidence module {target}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    _CACHE[module_name] = mod
    return mod


def validate_run_dir(run_dir: str | Path) -> dict[str, Any]:
    """Validate a run directory's evidence closure and return structured findings."""
    mod = load_evidence_module("validate_run")
    return mod.validate_run(Path(run_dir).expanduser().resolve())


__all__ = ["load_evidence_module", "validate_run_dir"]
