"""Legacy TUI Journal (.jou) -> PyFluent Modernization Auditor & Auto-GCI Plan Builder.

Provides:
  - ``audit_converted_pyfluent_script(script_text)``: scans a ``topy``-converted
    Python script for remaining ``execute_tui(...)`` islands, ``rp_vars``, and
    ``scheme`` calls, producing an actionable modernization checklist.
  - ``build_case_snapshot_gci_plan(base_case, refined_meshes)``: generates a
    reproducible ``CaseSnapshot(include_mesh=False)`` + functional ``reduction``
    multi-grid GCI orchestration spec.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

_EXEC_TUI_RE = re.compile(r"execute_tui\(\s*[\"']([^\"']+)[\"']\s*\)")


def audit_converted_pyfluent_script(script_text: str) -> dict[str, Any]:
    """Audit a ``topy``-converted PyFluent script for remaining legacy TUI/Scheme islands."""
    tui_islands = _EXEC_TUI_RE.findall(script_text)
    rpvar_calls = len(re.findall(r"\brp_vars\b", script_text))
    scheme_calls = len(re.findall(r"\bscheme\.(?:exec|eval|string_eval)\b", script_text))
    settings_calls = len(re.findall(r"\.settings\.", script_text))

    syntax_ok = True
    syntax_error = None
    try:
        ast.parse(script_text)
    except SyntaxError as exc:
        syntax_ok = False
        syntax_error = str(exc)

    total_ops = max(1, settings_calls + len(tui_islands) + rpvar_calls + scheme_calls)
    modernization_ratio = round(settings_calls / total_ops, 4)

    return {
        "status": "ok" if syntax_ok else "error",
        "syntax_ok": syntax_ok,
        "syntax_error": syntax_error,
        "settings_api_calls": settings_calls,
        "execute_tui_count": len(tui_islands),
        "execute_tui_islands": tui_islands[:50],
        "rp_vars_calls": rpvar_calls,
        "scheme_calls": scheme_calls,
        "modernization_ratio": modernization_ratio,
        "recommendation": (
            "Fully modernized to Settings API."
            if not tui_islands and not scheme_calls
            else "Use search_api(mode='auto') to replace remaining execute_tui/scheme islands with native Settings API."
        ),
    }


def build_case_snapshot_gci_plan(
    *,
    base_case: str | Path,
    medium_mesh: str | Path,
    fine_mesh: str | Path,
    target_expression: str,
    target_locations: list[str],
) -> dict[str, Any]:
    """Generate a reproducible CaseSnapshot(include_mesh=False) + Reduction GCI workflow plan."""
    return {
        "status": "ok",
        "workflow": "case_snapshot_auto_gci",
        "base_case": str(base_case),
        "grids": [
            {"level": "coarse", "mesh": str(base_case), "transfer": "source_session"},
            {"level": "medium", "mesh": str(medium_mesh), "transfer": "CaseSnapshot.apply_to(include_mesh=False)"},
            {"level": "fine", "mesh": str(fine_mesh), "transfer": "CaseSnapshot.apply_to(include_mesh=False)"},
        ],
        "reduction_target": {
            "expression": target_expression,
            "locations": list(target_locations),
        },
        "notes": [
            "CaseSnapshot(include_mesh=False) preserves each refined mesh while replicating all settings + Scheme rp-vars.",
            "Zone names across coarse/medium/fine meshes must match or apply_to() fails closed with ValueError.",
            "Feed the 3 converged reduction outputs directly into omp_platform.gci_sensitivity.compute_gci().",
        ],
    }
