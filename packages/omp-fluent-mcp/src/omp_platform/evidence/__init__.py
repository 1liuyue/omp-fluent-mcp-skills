"""Canonical platform bridge to the portable evidence-gate engine.

Exposes ``load_evidence_module(name)`` and direct helpers so ``omp_platform``
and ``pyfluent_mcp_compat`` can invoke ``validate_run``, ``init_run``, ``gate_table``,
``review_archive``, ``build_report``, ``figure_qc``, and ``diagnose_transcript``
through one stable package path without hardcoding ``.omp/skills/`` lookups.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_CHECKS_DIR = Path(__file__).resolve().parents[1] / "checks"
_CACHE: dict[str, Any] = {}


def load_evidence_module(module_name: str) -> Any:
    """Import and cache a module from the bundled ``omp_platform.checks`` engine."""
    if module_name in _CACHE:
        return _CACHE[module_name]
    if str(_CHECKS_DIR) not in sys.path:
        sys.path.append(str(_CHECKS_DIR))
    target = _CHECKS_DIR / f"{module_name}.py"
    if not target.is_file():
        raise FileNotFoundError(f"evidence module not found: {target}")
    mod = __import__(f"omp_platform.checks.{module_name}", fromlist=["*"])
    _CACHE[module_name] = mod
    return mod


def validate_run_dir(run_dir: str | Path) -> dict[str, Any]:
    """Validate a run directory's evidence closure and return structured findings."""
    mod = load_evidence_module("validate_run")
    return mod.validate_run(Path(run_dir).expanduser().resolve())


__all__ = ["load_evidence_module", "validate_run_dir"]
