"""Derive actions from the frozen operation scope, independently of the active Grant."""
from __future__ import annotations

from .capabilities import get_capability, time_capabilities

NON_EXECUTING_SCOPES = ('plan', 'read-only', 'preview', 'dry-run', 'check')


def stage_qualifications(spec: dict) -> list[str]:
    return sorted(get_capability(k).qualification_key for k in time_capabilities(spec)
                  if "qualify" in get_capability(k).required_actions)


def needs_task_report(spec: dict) -> bool:
    """An autonomous monitored solve delivers observations even without a rendering plan."""
    return bool(spec.get("figures")) or any(
        stage.get("monitor") is not None or stage.get("transient_monitor") is not None
        for stage in (spec.get("solution") or {}).get("stages", ())
    )


def required_solve_actions(spec: dict, *, delivery: bool = False) -> list[str]:
    actions = ["solve"]
    physics = spec.get("physics") or {}
    materials = [spec.get("fluid"), spec.get("material_spec"), *(spec.get("materials") or {}).values()]
    species = any(isinstance(m, dict) and m.get("species") for m in materials)
    reacting = physics.get("reactions") not in (None, "off", False)
    if (spec.get("schema_version") == 3 or stage_qualifications(spec)
            or physics.get("compressible") or str(physics.get("solver")).startswith("density-based")
            or ((spec.get("source") or {}).get("dimension") == 2 and (species or reacting))):
        actions.append("qualify")
    if "udf" in spec:
        actions.append("udf")
    if any((s.get("monitor") or {}).get("recovery") for s in (spec.get("solution") or {}).get("stages", [])):
        actions.append("recover")
    if delivery and needs_task_report(spec):
        actions.append("deliver")
    return actions


def compute_required_actions(spec: dict, *, include_report: bool = False) -> list[str]:
    """Static project minimum; an executing task can additionally promise a monitored report."""
    if isinstance(spec.get("spec"), dict) and isinstance(spec.get("schema_version"), str):
        spec = spec["spec"]
    if spec.get("schema_version") not in (2, 3):
        return ["solve"]
    actions = ["mesh", "qualify"] if "mesh" in spec else []
    if spec.get("solution") is not None or spec.get("execution") in ("regional_setup", "regional_solve"):
        actions.extend(required_solve_actions(spec))
    if "udf" in spec:
        actions.append("udf")
    if spec.get("figures") or (include_report and needs_task_report(spec)):
        actions.append("deliver")
    return list(dict.fromkeys(actions)) or ["solve"]
