"""Offline CaseGraph restart compatibility. No solver state or licence is touched."""
from __future__ import annotations

from typing import get_args

from ..ir import CaseGraphSpec
from ..ir.schema import Transition

DIRECT = "direct_case_data"
INTERPOLATE = "interpolation_restart"
COLD = "cold_start_required"


def _topology(spec, *, bindings):
    """Mesh names may change during interpolation. Roles and connectivity may not."""
    top = spec.topology.model_dump(exclude_none=True)
    top.pop("entity_groups")
    for interface in top["interfaces"].values():
        interface.pop("contact_resistance_m2_k_w", None)
    for region in top["regions"].values():
        region.pop("material")
    top["boundaries"] = {
        role: bc.model_dump(include={"kind", "zone", "region"})
        for role, bc in spec.boundaries.items()
    }
    if not bindings:
        for group in ("regions", "interfaces", "periodic_pairs", "boundaries"):
            for item in top[group].values():
                for key in ("zone", "shadow_zone", "zones"):
                    item.pop(key, None)
    return top


def _models(spec):
    physics = spec.physics
    return (physics.flow.solver, physics.flow.compressible, physics.thermal,
            physics.turbulence, physics.radiation, physics.dpm.enabled, physics.dpm.coupling)


def _expressions(spec):
    from ..ir.schema import NamedExpressionRef, SinusoidalLawSpec

    laws = {role: bc.values for role, bc in spec.boundaries.items()}
    if spec.boundary_defaults:
        for kind in ("wall", "symmetry"):
            default = getattr(spec.boundary_defaults, kind)
            if default:
                laws[("default", kind)] = default.values
    return spec.named_expressions, {
        (role, key, index): value
        for role, values in laws.items() for key, field in values.items()
        for index, value in enumerate(field if isinstance(field, list) else [field])
        if isinstance(value, (NamedExpressionRef, SinusoidalLawSpec))
    }


def assess_warmstart(
    parent_spec: dict | CaseGraphSpec | None,
    child_spec: dict | CaseGraphSpec, *,
    requested_mode: str = "auto",
    allowed_transitions: tuple[Transition, ...] = (),
    parent_host_fingerprint: str | None = None,
    child_host_fingerprint: str | None = None,
    parent_sp: str | None = None,
    child_sp: str | None = None,
) -> dict:
    """Compare v4 inputs. A missing parent is a cold root.

    A case_data source carries its own restart contract. Mesh/CAD sources
    can declare transitions on the incoming study edge, outside the IR.
    """
    if requested_mode not in ("auto", DIRECT, INTERPOLATE, COLD):
        raise ValueError("unknown_warmstart_mode")
    child = CaseGraphSpec.model_validate(child_spec)
    allowed = set(allowed_transitions)
    if not allowed.issubset(get_args(Transition)):
        raise ValueError("unknown_transition")
    if child.source.kind == "case_data":
        declared = set(child.source.allowed_transitions or ())
        if not allowed <= declared:
            raise ValueError("transition_outside_source_contract")
        allowed = declared

    reasons = []
    required = set()
    if parent_spec is None:
        reasons.append("no_parent")
        mode = COLD
    else:
        parent = CaseGraphSpec.model_validate(parent_spec)
        old, new = parent.source, child.source
        for key in ("dimension", "two_dim_space", "coord_unit", "kind", "data_sha256"):
            if getattr(old, key) != getattr(new, key):
                reasons.append(f"source_{key}_changed")
        if old.kind == "cad" and old.sha256 != new.sha256:
            reasons.append("geometry_changed")
        remesh = old.sha256 != new.sha256 or parent.mesh_intent != child.mesh_intent
        if remesh:
            required.add("mesh_interpolation_restart")
        if _topology(parent, bindings=not remesh) != _topology(child, bindings=not remesh):
            reasons.append("incompatible_topology")

        before, after = parent.physics, child.physics
        if (before.flow.solver == "none") != (after.flow.solver == "none"):
            reasons.append("conduction_flow_switch")
        if before.species != after.species:
            reasons.append("incompatible_species")
        if before.multiphase != after.multiphase:
            reasons.append("incompatible_multiphase")
        if before.flow.time_mode != after.flow.time_mode:
            if before.flow.time_mode == "steady":
                required.add("steady_to_transient")
            else:
                reasons.append("transient_to_steady")
        if _models(parent) != _models(child):
            required.add("model_upgrade")
        if _expressions(parent) != _expressions(child):
            required.add("bc_expression_update")
        reasons.extend(f"undeclared:{key}" for key in sorted(required - allowed))
        mode = COLD if reasons else INTERPOLATE if remesh else DIRECT

    if requested_mode in (DIRECT, INTERPOLATE) and requested_mode != mode:
        raise ValueError(f"incompatible_warmstart:{requested_mode}:{mode}:{reasons}")
    if requested_mode == COLD and mode != COLD:
        mode = COLD
        reasons.append("explicit_cold_start")
    cross = parent_sp != child_sp or parent_host_fingerprint != child_host_fingerprint
    return dict(mode=mode, requested_mode=requested_mode, reasons=reasons,
                required_transitions=sorted(required), allowed_transitions=sorted(allowed),
                parent_host_fingerprint=parent_host_fingerprint, child_host_fingerprint=child_host_fingerprint,
                parent_sp=parent_sp, child_sp=child_sp, cross_sp_host_change=cross,
                requires_micro_qualification=cross)
