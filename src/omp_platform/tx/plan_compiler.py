"""Deterministic PatchOp and transaction-plan compiler for CaseSpecIR."""
from __future__ import annotations

from typing import Any

from .ir_types import (
    CANONICAL_TURBULENCE_MODELS,
    LIVE_PYFLUENT_PATCH_KEYS,
    CaseSpecIR,
    CompiledTransactionPlan,
    PatchOp,
    _opt_str,
    is_finite_number,
)
from .precheck import evaluate_precheck


def compile_patch_ops(patch: dict[str, Any]) -> list[PatchOp]:
    """Validate and compile a patch dict into deterministically ordered PatchOps.

    Execution order invariant:
    10: setup_energy
    15: setup_turbulence
    20: boundary conditions (velocity_inlet / mass_flow_inlet / wall heat_flux)
    30: run_iterations
    """
    if not isinstance(patch, dict):
        raise ValueError("patch must be a dictionary")

    unsupported = sorted(set(patch.keys()) - LIVE_PYFLUENT_PATCH_KEYS)
    if unsupported:
        raise ValueError(f"unsupported_patch_keys: {unsupported}")
    for key in ("boundary", "thermal_boundary"):
        if key in patch and (not isinstance(patch[key], str) or not patch[key].strip()):
            raise ValueError(f"{key} must be a non-empty string")
    if "thermal_boundary" in patch and "heat_flux_w_m2" not in patch:
        raise ValueError("thermal_boundary requires heat_flux_w_m2")
    if "boundary" in patch and not ({"mass_flow_kg_s", "velocity_m_s"} & patch.keys()) and (
        "heat_flux_w_m2" not in patch or "thermal_boundary" in patch
    ):
        raise ValueError("boundary requires an inlet condition or wall heat flux")

    ops: list[PatchOp] = []
    boundary = _opt_str(patch.get("boundary"))
    thermal_boundary = _opt_str(patch.get("thermal_boundary")) or boundary

    if "energy_enabled" in patch:
        if not isinstance(patch["energy_enabled"], bool):
            raise ValueError("energy_enabled must be a boolean")
        ops.append(PatchOp(op_type="setup_energy", order=10, params={"enabled": patch["energy_enabled"]}))

    if "turbulence_model" in patch:
        tm = str(patch["turbulence_model"]).strip().lower()
        if tm not in CANONICAL_TURBULENCE_MODELS:
            raise ValueError(f"Unsupported turbulence_model: {tm!r}")
        model = "sst-k-omega" if tm == "k-omega-sst" else tm
        ops.append(PatchOp(op_type="setup_turbulence", order=15, params={"model": model}))

    if "velocity_m_s" in patch and "mass_flow_kg_s" in patch:
        raise ValueError("Cannot specify both 'velocity_m_s' and 'mass_flow_kg_s' in the same patch")

    if "velocity_m_s" in patch:
        if not boundary:
            raise ValueError("velocity_m_s requires a non-empty 'boundary' name")
        if not is_finite_number(patch["velocity_m_s"]):
            raise ValueError("velocity_m_s must be a finite number")
        ops.append(
            PatchOp(
                op_type="set_velocity_inlet",
                order=20,
                boundary=boundary,
                params={"velocity_m_s": float(patch["velocity_m_s"])},
            )
        )

    if "mass_flow_kg_s" in patch:
        if not boundary:
            raise ValueError("mass_flow_kg_s requires a non-empty 'boundary' name")
        if not is_finite_number(patch["mass_flow_kg_s"]):
            raise ValueError("mass_flow_kg_s must be a finite number")
        ops.append(
            PatchOp(
                op_type="set_mass_flow_inlet",
                order=20,
                boundary=boundary,
                params={"mass_flow_kg_s": float(patch["mass_flow_kg_s"])},
            )
        )

    if "heat_flux_w_m2" in patch:
        if not thermal_boundary:
            raise ValueError("heat_flux_w_m2 requires a non-empty 'thermal_boundary' or 'boundary' name")
        if not is_finite_number(patch["heat_flux_w_m2"]):
            raise ValueError("heat_flux_w_m2 must be a finite number")
        ops.append(
            PatchOp(
                op_type="set_wall_heat_flux",
                order=20,
                boundary=thermal_boundary,
                params={"heat_flux_w_m2": float(patch["heat_flux_w_m2"])},
            )
        )

    if "iterations" in patch:
        iters = patch["iterations"]
        if type(iters) is not int or iters <= 0:
            raise ValueError("iterations must be a positive integer")
        ops.append(PatchOp(op_type="run_iterations", order=30, params={"iterations": iters}))

    if not ops:
        raise ValueError("patch must contain a solver operation")
    ops.sort(key=lambda op: (op.order, op.op_type, op.boundary or ""))
    return ops


def compile_transaction_plan(
    spec: dict[str, Any] | CaseSpecIR,
    patch: dict[str, Any],
    *,
    boundary_areas: dict[str, float] | None = None,
    strict_missing_areas: bool = False,
    registered_source: str | None = None,
) -> CompiledTransactionPlan:
    """Compile once per request. A blocked physical precheck never carries executable ops."""
    graph = isinstance(spec, dict) and spec.get("schema_version") == 4
    if graph:
        if not spec.get("confirmed") or "expanded_boundaries" not in spec:
            raise ValueError("confirmed compiled graph required")
        if set(patch) not in ({"build_mesh"}, {"register_boundary_areas"}, {"recovery"}, {"save_reload"}, {"initialize"}, {"solve_spec"}):
            raise ValueError("requires a bound v4 solver")
        spec_ir = CaseSpecIR(compiled_graph=spec)
    else:
        spec_ir = CaseSpecIR.from_raw(spec)
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    if registered_source is not None and not isinstance(registered_source, str):
        raise ValueError("registered_source must be a path string")
    intent = spec_ir.extras
    if boundary_areas is not None and not isinstance(boundary_areas, dict):
        raise ValueError("boundary_areas must be an object")
    areas = {}
    for name, value in (boundary_areas or {}).items():
        if not isinstance(name, str) or not name.strip() or not is_finite_number(value) or value <= 0:
            raise ValueError(f"boundary_areas.{name} requires a positive finite area in m²")
        areas[name] = float(value)
    if graph and patch.keys() == {"solve_spec"}:
        from .execution_plan import compile_schedule
        ops, expected = compile_schedule(spec, patch, registered_source)
        return CompiledTransactionPlan(spec_ir, patch, ops, expected, evaluate_precheck(spec_ir, {}), areas)
    if "build_mesh" in patch:
        if not graph or patch["build_mesh"] is not True or not registered_source or areas:
            raise ValueError("build_mesh requires frozen graph and registered input only")
        mesh = spec.get("mesh_intent") or {}
        recipe = mesh.get("recipe")
        if not recipe or mesh.get("native_meshing_ops"):
            raise ValueError("a validated mesh recipe is required")
        source = spec["source"]
        backend = {"external-mesh-import": "external-import", "gmsh-hxt-bl-poly": "gmsh",
                   "fluent-watertight-polyhexcore": ("fluent-ftm" if recipe.get("workflow_type") == "Fault-tolerant Meshing"
                                                    else "fluent-watertight")}[recipe["method"]]
        if mesh["backend"] != backend or source["dimension"] != 3 or (
                (source["kind"] in ("mesh", "case")) if backend == "external-import" else source["kind"] == "cad") is False:
            raise ValueError("mesh recipe conflicts with frozen source or backend")
        bcs = spec["expanded_boundaries"]
        regions = sorted(r["zone"] for r in spec["topology"]["regions"].values())
        params = dict(recipe=recipe, source_path=registered_source, sha256=source["sha256"],
                      zones={r: b["zone"] for r, b in bcs.items()}, kinds={r: b["kind"] for r, b in bcs.items()})
        if len(regions) == 1:
            params["region"] = regions[0]
        else:
            params["regions"] = regions
        return CompiledTransactionPlan(spec_ir, patch, [PatchOp("build_mesh", 0, params)],
                                       {"input_sha256": source["sha256"]}, evaluate_precheck(spec_ir, {}), {})
    if patch.keys() & {"initialize", "save_reload"}:
        if len(patch) != 1:
            raise ValueError("manual controls require an exclusive patch")
        if "initialize" in patch:
            method = patch["initialize"]
            frozen = (intent.get("execution") or {}).get("initialization")
            if graph and (not spec.get("confirmed") or not frozen or spec.get("study_point", {}).get("parent_id")):
                raise ValueError("initialization requires a confirmed cold-start graph")
            if (method not in ("hybrid", "standard") or frozen not in (None, method)
                    or (intent.get("source") or {}).get("kind") == "case_data"):
                raise ValueError("invalid initialization or conflict with frozen solution")
            op = PatchOp("initialize", 0, {"method": method})
        else:
            if patch["save_reload"] is not True:
                raise ValueError("save_reload requires true")
            op = PatchOp("save_verify", 0, {})
        return CompiledTransactionPlan(spec_ir, patch, [op], {"solution_available": True},
                                       evaluate_precheck(spec_ir, {}), areas)
    if patch.keys() == {"register_boundary_areas"}:
        if patch["register_boundary_areas"] is not True or not areas:
            raise ValueError("register_boundary_areas requires true and non-empty boundary_areas in m²")
        bindings = intent["expanded_boundaries"] if graph else intent.get("bindings")
        if (graph or bindings) and areas.keys() - {b["zone"] for b in bindings.values()}:
            raise ValueError("boundary_areas includes a zone outside the frozen bindings")
        op = PatchOp("register_boundary_areas", 0, {"boundary_areas": areas})
        return CompiledTransactionPlan(spec_ir, patch, [op], {"boundary_areas": areas},
                                       evaluate_precheck(spec_ir, {}), areas)
    if patch.keys() == {"recovery"}:
        request = patch["recovery"]
        allowed = {"symptom", "current_residual", "proposed_changes", "proposed_action"}
        if (not isinstance(request, dict) or request.keys() - allowed
                or not isinstance(request.get("symptom"), str) or not request["symptom"].strip()
                or not is_finite_number(request.get("current_residual"))
                or not isinstance(request.get("proposed_action", ""), str)):
            raise ValueError("recovery requires symptom, finite current_residual and proposed_changes")
        changes = request.get("proposed_changes")
        if not isinstance(changes, dict) or len(changes) != 1:
            raise ValueError("recovery requires exactly one adjustment")
        key, value = next(iter(changes.items()))
        if key not in {"urf_momentum", "urf_pressure"} or not is_finite_number(value) or not 0 < value <= 1:
            raise ValueError("recovery permits one momentum or pressure relaxation factor in (0, 1]")
        op = PatchOp("set_relaxation", 15, {"name": key, "value": float(value)})
        return CompiledTransactionPlan(spec_ir, patch, [op], changes, evaluate_precheck(spec_ir, {}), areas)
    if patch.keys() & {"load_source", "solve_spec"}:
        raise ValueError("load_source and solve_spec require a bound CaseGraph IR v4")
    if {"velocity_m_s", "mass_flow_kg_s"} <= patch.keys():
        conflict = evaluate_precheck(spec_ir, patch, boundary_areas=areas, strict_missing_areas=strict_missing_areas)
        return CompiledTransactionPlan(spec_ir, patch, (), {}, conflict, areas)
    ops = compile_patch_ops(patch)
    normalized = dict(patch)
    for key in ("boundary", "thermal_boundary"):
        if key in normalized:
            normalized[key] = normalized[key].strip()
    for op in ops:
        if op.op_type == "setup_turbulence":
            normalized["turbulence_model"] = op.params["model"]
        elif op.boundary is not None:
            normalized.update(op.params)
    precheck = evaluate_precheck(spec_ir, normalized, boundary_areas=areas, strict_missing_areas=strict_missing_areas)
    return CompiledTransactionPlan(spec_ir, normalized, ops, normalized, precheck, areas)
