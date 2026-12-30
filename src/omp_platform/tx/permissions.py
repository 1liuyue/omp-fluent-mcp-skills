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
        s.get("monitor") or s.get("transient_monitor") for s in (spec.get("execution") or {}).get("stages", [])
    ) or any(
        obs.get("monitor_tol") is not None for obs in spec.get("observations", {}).values()
    )


def required_solve_actions(spec: dict, *, delivery: bool = False) -> list[str]:
    actions = ["solve"]
    physics = spec.get("physics") or {}
    flow = physics.get("flow", {})
    if (stage_qualifications(spec) or flow.get("compressible")
            or str(flow.get("solver")).startswith("density-based")
            or len(spec.get("topology", {}).get("regions", {})) > 1
            or physics.get("species", {}).get("enabled")):
        actions.append("qualify")
    if spec.get("udf_extensions"):
        actions.append("udf")
    if ((spec.get("execution") or {}).get("recovery") == "checkpoint-retry"
            or any((s.get("monitor") or {}).get("recovery") for s in (spec.get("execution") or {}).get("stages", []))):
        actions.append("recover")
    if delivery and needs_task_report(spec):
        actions.append("deliver")
    return actions


def compute_required_actions(spec: dict, *, include_report: bool = False) -> list[str]:
    """Static project minimum; an executing task can additionally promise a monitored report."""
    if isinstance(spec.get("spec"), dict) and isinstance(spec.get("schema_version"), str):
        spec = spec["spec"]
    actions = ["mesh", "qualify"] if spec.get("mesh_intent") else []
    if spec.get("execution"):
        actions.extend(required_solve_actions(spec))
    if spec.get("udf_extensions"):
        actions.append("udf")
    if spec.get("figures") or (include_report and needs_task_report(spec)):
        actions.append("deliver")
    return list(dict.fromkeys(actions)) or ["solve"]
