"""Declarative YAML/JSON Case-Setup Compiler & Pre-Solve State Diff Sentinel.

Compiles a structured ``setup_spec`` dict into a single deterministic,
topologically ordered PyFluent script using ``.set_state(...)``, and computes
structured recursive diffs between before/after ``state_with_units()`` or
``get_state()`` snapshots to expose silent Fluent side effects.
"""
from __future__ import annotations

from typing import Any

_TOPOLOGICAL_ORDER = (
    "exposure_level",
    "general",
    "models",
    "materials",
    "boundary_conditions",
    "cell_zone_conditions",
    "methods",
    "controls",
    "report_definitions",
)


def compile_setup_spec(spec: dict[str, Any], *, session_var: str = "session") -> dict[str, Any]:
    """Compile a declarative CFD setup dictionary into a single atomic PyFluent script."""
    if not isinstance(spec, dict) or not spec:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "setup spec must be a non-empty dict",
        }

    lines: list[str] = [
        "# Auto-compiled declarative PyFluent setup (topological dependency order)",
    ]
    emitted_sections: list[str] = []

    if "exposure_level" in spec and spec["exposure_level"]:
        lvl = str(spec["exposure_level"]).strip().upper()
        lines.append(f"{session_var}.settings.set_exposure_level({lvl!r})")
        emitted_sections.append("exposure_level")

    if isinstance(spec.get("general"), dict):
        lines.append(f"{session_var}.settings.setup.general.set_state({spec['general']!r})")
        emitted_sections.append("general")

    if isinstance(spec.get("models"), dict):
        for model_name, model_cfg in spec["models"].items():
            lines.append(
                f"{session_var}.settings.setup.models.{model_name}.set_state({model_cfg!r})"
            )
        emitted_sections.append("models")

    if isinstance(spec.get("materials"), dict):
        mats = spec["materials"]
        for copy_item in mats.get("copy_from_database") or []:
            mtype = copy_item.get("type", "fluid")
            mname = copy_item["name"]
            lines.append(
                f"{session_var}.settings.setup.materials.database.copy_by_name(type={mtype!r}, name={mname!r})"
            )
        for mat_kind in ("fluid", "solid"):
            if isinstance(mats.get(mat_kind), dict):
                for mname, mcfg in mats[mat_kind].items():
                    lines.append(
                        f"{session_var}.settings.setup.materials.{mat_kind}[{mname!r}].set_state({mcfg!r})"
                    )
        emitted_sections.append("materials")

    if isinstance(spec.get("boundary_conditions"), dict):
        for bc_type, zones in spec["boundary_conditions"].items():
            if isinstance(zones, dict):
                for zone_name, zcfg in zones.items():
                    lines.append(
                        f"{session_var}.settings.setup.boundary_conditions.{bc_type}[{zone_name!r}].set_state({zcfg!r})"
                    )
        emitted_sections.append("boundary_conditions")

    if isinstance(spec.get("cell_zone_conditions"), dict):
        for cz_type, zones in spec["cell_zone_conditions"].items():
            if isinstance(zones, dict):
                for zone_name, zcfg in zones.items():
                    lines.append(
                        f"{session_var}.settings.setup.cell_zone_conditions.{cz_type}[{zone_name!r}].set_state({zcfg!r})"
                    )
        emitted_sections.append("cell_zone_conditions")

    if isinstance(spec.get("methods"), dict):
        lines.append(f"{session_var}.settings.solution.methods.set_state({spec['methods']!r})")
        emitted_sections.append("methods")

    if isinstance(spec.get("controls"), dict):
        lines.append(f"{session_var}.settings.solution.controls.set_state({spec['controls']!r})")
        emitted_sections.append("controls")

    if isinstance(spec.get("report_definitions"), dict):
        for rtype, defs in spec["report_definitions"].items():
            if isinstance(defs, dict):
                for rname, rcfg in defs.items():
                    lines.append(
                        f"{session_var}.settings.solution.report_definitions.{rtype}[{rname!r}] = {rcfg!r}"
                    )
        emitted_sections.append("report_definitions")

    return {
        "status": "ok",
        "sections_compiled": emitted_sections,
        "line_count": len(lines),
        "code": "\n".join(lines) + "\n",
    }


def diff_state_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    prefix: str = "",
) -> dict[str, Any]:
    """Recursively diff two settings state snapshots to expose implicit solver side effects."""
    changes: list[dict[str, Any]] = []

    def _walk(b: Any, a: Any, path: str) -> None:
        if isinstance(b, dict) and isinstance(a, dict):
            all_keys = sorted(set(b.keys()) | set(a.keys()))
            for k in all_keys:
                child_path = f"{path}.{k}" if path else str(k)
                if k not in b:
                    changes.append({"path": child_path, "kind": "added", "after": a[k]})
                elif k not in a:
                    changes.append({"path": child_path, "kind": "removed", "before": b[k]})
                else:
                    _walk(b[k], a[k], child_path)
        elif b != a:
            changes.append({"path": path, "kind": "modified", "before": b, "after": a})

    _walk(before, after, prefix)
    return {
        "changed_count": len(changes),
        "changes": changes,
    }
