"""Compile a solver-independent snapshot and ordered obligations, with no I/O."""
import json

from ..spec_identity import canonical_digest, normalized_identity, physical_intent
from .physics_modules import PHYSICS_REGISTRY
from .precheck import precheck_case_graph
from .schema import CaseGraphSpec


def compile_case_graph(raw: dict | CaseGraphSpec, *, discovered_zones: dict[str, str] | None = None,
                       connectivity: dict[str, list[str]] | None = None) -> dict:
    if isinstance(raw, CaseGraphSpec):
        raw = raw.model_dump(exclude_none=True)
    spec = CaseGraphSpec.model_validate(raw)
    checked = precheck_case_graph(spec, discovered_zones=discovered_zones, connectivity=connectivity)
    frozen = spec.model_dump(mode="json", exclude_none=True)
    if spec.source.two_dim_space == "planar":
        frozen["source"]["integral_scale"] = spec.source.integral_scale
    for role, shadow in checked.periodic_shadows.items():
        frozen["topology"]["periodic_pairs"][role]["shadow_zone"] = shadow
    frozen["expanded_boundaries"] = {
        role: bc.model_dump(mode="json", exclude_none=True)
        for role, bc in checked.expanded_boundaries.items()
    }
    # Recompilation of the frozen spec has only the inventory. Preserve
    # resolved roles in that spec, leaving the source and its digest intact.
    if connectivity is not None:
        for role in frozen["boundaries"]:
            frozen["boundaries"][role] = frozen["expanded_boundaries"][role]
        for kind, template in frozen.get("boundary_defaults", {}).items():
            owners = {bc.region for role, bc in checked.expanded_boundaries.items()
                      if role.startswith("@default:") and bc.kind == kind}
            if len(owners) == 1 and None not in owners:
                template["region"] = owners.pop()
    frozen["resolved_entity_groups"] = {
        role: {"resolved_zones": zones} for role, zones in checked.resolved_entity_groups.items()
    }
    if spec.execution:
        from ..convergence.criteria import equations, residual_plan, suggested_observables

        physics = spec.physics
        species = physics.species.components if physics.species.enabled else ()
        for stage in frozen["execution"]["stages"]:
            monitor = stage.get("monitor")
            if not monitor:
                if physics.flow.time_mode == "transient":
                    names = equations(spec.source.dimension, physics.turbulence, physics.thermal.enabled, species)
                    stage["residual_targets"], _ = residual_plan(names, stage["residual_targets"], [])
                continue
            if physics.flow.time_mode != "steady":
                raise ValueError("steady monitor requires steady flow")
            names = (['energy'] if physics.flow.solver == 'none' else
                     equations(spec.source.dimension, physics.turbulence, physics.thermal.enabled, species))
            limits, sources = residual_plan(names, stage["residual_targets"], [monitor["residual_limits"]])
            if monitor["recovery"] and spec.execution.coupling != "SIMPLE":
                raise ValueError("relaxation recovery requires SIMPLE")
            if not monitor["observables"]:
                monitor["observables"] = suggested_observables(
                    checked.expanded_boundaries, physics.thermal.enabled, species)
            monitor.update(residual_limits=limits, policy_version=2, residual_sources=sources)
    meshing_ops = spec.mesh_intent and spec.mesh_intent.native_meshing_ops
    extended = bool(spec.native_settings_ops or meshing_ops)
    tier = "tier3_udf" if spec.udf_extensions else "tier2_extended" if extended else "tier1_only"
    clauses = PHYSICS_REGISTRY.clauses(spec)
    plan = []
    if extended:
        plan.append("require_api_tree")
    if spec.udf_extensions:
        plan.append("require_udf_audit")
    if spec.mesh_intent:
        plan.append("mesh")
    plan.extend(["load_source", "apply_tier1"])
    if spec.native_settings_ops:
        plan.append("apply_tier2")
    plan.append("readback_tier1_and_tier2" if extended else "readback_tier1")
    if spec.execution:
        plan.append("execute")
    plan.extend(f"observe:{name}" for name in checked.observation_order)
    plan.extend(f"check:{name}" for name in clauses)
    snapshot = dict(
        spec=frozen, spec_sha256=canonical_digest(raw),
        mutation_tier=tier, conservation_clauses=clauses, plan=plan,
        monitors=sorted(name for name, obs in spec.observations.items() if obs.monitor_tol is not None),
        **normalized_identity(frozen, physical_intent(frozen)),
    )
    # Stable order even for clients serializing without sort_keys.
    return json.loads(json.dumps(snapshot, sort_keys=True, allow_nan=False))
