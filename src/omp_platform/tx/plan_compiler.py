"""Deterministic PatchOp and transaction-plan compiler for CaseSpecIR."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from omp_platform.verdicts import Verdict

from .capabilities import assess_physical_wellposedness
from .ir_types import (
    CANONICAL_TURBULENCE_MODELS,
    LIVE_PYFLUENT_PATCH_KEYS,
    CaseSpecIR,
    CompiledTransactionPlan,
    PatchOp,
    UnsupportedRoute,
    _opt_str,
    is_finite_number,
    regional_execution_issue,
)
from .execution_plan import attach_reports, compile_schedule
from .far_field import far_field_reference
from .spec_fields import validate_coordinate_scaling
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


def check_execution_route(spec: CaseSpecIR, *, solve: bool, generated_mesh: bool = False) -> None:
    """Check declared intent before freeze and the actual solver source at preview."""
    if spec.extras.get('schema_version') == 3:
        raise UnsupportedRoute([regional_execution_issue()])
    issues = []
    # A mesh recipe consumes CAD or an external mesh, not the eventual solver input.
    if not generated_mesh:
        source = spec.extras['source']
        if source['coord_unit'] != 'm' and not source.get('scale_factor'):
            issues.append(dict(field='source.coord_unit', code='solver_requires_si',
                               message='solver import currently requires SI mesh coordinates or explicit scale_factor; no implicit scaling'))
        if source['kind'] not in {'mesh', 'case', 'case_data'}:
            issues.append(dict(field='source.kind', code='unsupported_solver_source',
                               message='expected mesh, case or case_data'))
    if solve:
        if not spec.extras.get('solution'):
            raise ValueError('solve_spec requires a frozen solution schedule')
        wp = assess_physical_wellposedness(spec.extras)
        issues.extend(wp['issues'])
    if issues:
        raise UnsupportedRoute(issues)


def compile_transaction_plan(
    spec: dict[str, Any] | CaseSpecIR,
    patch: dict[str, Any],
    *,
    boundary_areas: dict[str, float] | None = None,
    strict_missing_areas: bool = False,
    registered_source: str | None = None,
) -> CompiledTransactionPlan:
    """Compile once per request. A blocked physical precheck never carries executable ops."""
    spec_ir = CaseSpecIR.from_raw(spec)
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    if spec_ir.extras.get('schema_version') in (2, 3):
        validate_coordinate_scaling(spec_ir.extras.get('source', {}), spec_ir.extras.get('mesh'))
    if spec_ir.extras.get('schema_version') == 3:
        from .regional_setup import compile_setup
        return compile_setup(spec_ir, patch, registered_source, boundary_areas)
    if boundary_areas is not None and not isinstance(boundary_areas, dict):
        raise ValueError("boundary_areas must be an object")
    areas = {}
    for name, value in (boundary_areas or {}).items():
        if not isinstance(name, str) or not name.strip() or not is_finite_number(value) or value <= 0:
            raise ValueError(f"boundary_areas.{name} requires a positive finite area in m²")
        areas[name] = float(value)
    if patch.keys() == {'build_mesh'}:
        if patch['build_mesh'] is not True or not registered_source or not spec_ir.extras.get('mesh') or areas:
            raise ValueError('build_mesh requires the frozen recipe and registered input only')
        cfg = spec_ir.extras
        params = dict(recipe=cfg['mesh'], source_path=registered_source, sha256=cfg['source']['sha256'],
                      zones={r: b['zone'] for r, b in cfg['bindings'].items()},
                      kinds={r: b['kind'] for r, b in cfg['boundaries'].items()}, region=next(iter(cfg['regions'])))
        return CompiledTransactionPlan(spec_ir, patch, [PatchOp('build_mesh', 0, params)],
                                       {'input_sha256': params['sha256']}, evaluate_precheck(spec_ir, {}), {})
    if spec_ir.extras.get('mesh') and patch.keys() not in ({'solve_spec'}, {'load_source'}):
        raise ValueError('generated mesh areas and physics require a fresh run')
    if patch.keys() & {"initialize", "save_reload"}:
        if len(patch) != 1:
            raise ValueError("manual controls require an exclusive patch")
        if "initialize" in patch:
            method = patch["initialize"]
            frozen = (spec_ir.extras.get("solution") or {}).get("initialization")
            if (method not in ("hybrid", "standard") or frozen not in (None, method)
                    or (spec_ir.extras.get("source") or {}).get("kind") == "case_data"):
                raise ValueError("invalid initialization or conflict with frozen solution")
            op = PatchOp("initialize", 0, {"method": method})
        else:
            if patch["save_reload"] is not True:
                raise ValueError("save_reload requires true")
            op = PatchOp("save_verify", 0, {})
        return CompiledTransactionPlan(spec_ir, dict(patch), [op], {"solution_available": True},
                                       evaluate_precheck(spec_ir, {}), areas)
    if patch.keys() == {"register_boundary_areas"}:
        if patch["register_boundary_areas"] is not True or not areas:
            raise ValueError("register_boundary_areas requires true and non-empty boundary_areas in m²")
        bindings = spec_ir.extras.get("bindings")
        if bindings and areas.keys() - {b["zone"] for b in bindings.values()}:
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
        return CompiledTransactionPlan(spec_ir, patch, [op], dict(changes), evaluate_precheck(spec_ir, {}), areas)
    if patch.keys() in ({"load_source"}, {"solve_spec"}):
        source = spec_ir.extras.get("source")
        if next(iter(patch.values())) is not True or not registered_source or not isinstance(source, dict):
            raise ValueError("load_source requires true and a verified registered project source")
        check_execution_route(spec_ir, solve='solve_spec' in patch)
        kind = source["kind"]
        op = PatchOp(f"load_{kind}", 0, {"source_path": registered_source, "sha256": source["sha256"],
                                         "dimension": source["dimension"]})
        zones = {v["zone"]: spec_ir.extras["boundaries"][role]["kind"] for role, v in spec_ir.extras["bindings"].items()}
        pre_convert = {
            v["zone"]: spec_ir.extras["boundaries"][role]["convert_from_kind"]
            for role, v in spec_ir.extras["bindings"].items()
            if kind != "case_data" and spec_ir.extras["boundaries"][role].get("convert_from_kind")
        }
        if source.get('scale_factor') not in (None, 1.):
            op.params['scale_factor'] = source['scale_factor']
        if pre_convert:
            op.params["pre_convert_zones"] = pre_convert
        expected = {"source_sha256": source["sha256"], "cell_zones": sorted(spec_ir.extras["regions"]),
                    "boundary_zones": zones}
        if kind == "case_data":
            op.params["data_sha256"] = source["data_sha256"]
            expected.update(data_sha256=source["data_sha256"], solution_available=True)
        ops = [op]
        if "solve_spec" in patch:
            cfg = spec_ir.extras["solution"]
            physics = spec_ir.extras['physics']
            material = spec_ir.extras['material_spec']
            settings = {'physics': physics, 'material': material, 'regions': sorted(spec_ir.extras['regions']),
                        'dimension': source['dimension'],
                        # Stage updates mutate the active settings, never the frozen spec.
                        'conditions': {spec_ir.extras['bindings'][role]['zone']: deepcopy(bc)
                                       for role, bc in sorted(spec_ir.extras['boundaries'].items())}}
            if 'scale_factor' in op.params:
                settings['scale_factor'] = op.params['scale_factor']
            if source.get('allowed_transitions'):
                settings['allowed_transitions'] = list(source['allowed_transitions'])
            attach_reports(settings, spec_ir.extras)
            if source['dimension'] == 2 and physics.get('two_dim_space') != 'axisymmetric':
                settings['planar'] = dict(physical_depth_m=source['planar_depth_m'],
                                          reference_depth_m=source.get('reference_depth_m', 1.),
                                          integral_scale=source.get('integral_scale', 1.))
            if 'prior_conditions' in source:
                settings['prior_conditions'] = source['prior_conditions']
            if 'residual_scaling' in cfg:
                settings['residual_basis'] = dict(scaling=cfg['residual_scaling'], normalize=cfg['normalize_residuals'])
                settings['residual_criteria'] = cfg['residual_criteria']
            ops.append(PatchOp('verify_setup' if kind == 'case_data' else 'configure_flow', 10, settings))
            if 'species' in material:
                ops.append(PatchOp('verify_species', 15, {'species': material['species']}))
            if any(s.get('monitor') or s.get('transient_monitor') for s in cfg['stages']):
                settings['tolerances'] = spec_ir.extras['balance_limits']
                if 'pressure-far-field' in zones.values():
                    # Keep the initial audit scale separate from mutable BCs and Fluent report settings.
                    settings['balance_reference_values'] = far_field_reference({
                        'boundaries': settings['conditions'], 'physics': physics, 'fluid': material, 'source': source,
                        'reference_values': settings.get('reference_values'),
                        'operating_point': {'characteristic_length_m': spec_ir.operating_point.characteristic_length_m},
                    })
                settings['residual_criteria'] = cfg['residual_criteria']
                settings['roles'] = {role: binding['zone'] for role, binding in spec_ir.extras['bindings'].items()}
                settings['extra_reports'] = sorted({(settings['roles'][obs[key]], obs['field'])
                    for stage in cfg['stages'] for obs in (stage.get('monitor') or {}).get('observables', {}).values()
                    for key in ('role', 'reference_role') if key in obs
                    if obs['field'] in ('pressure_pa', 'speed_m_s')})
                if any((s.get('transient_monitor') or {}).get('port_statistics') for s in cfg['stages']):
                    from ..convergence.transient_metrics import port_zones
                    if physics.get('compressible') or not material.get('density_kg_m3') or material.get('density_law', 'constant') != 'constant':
                        raise ValueError('constant_density_port_statistics_required')
                    groups = port_zones(settings['conditions'])
                    extra = {(zone, 'pressure_pa') for group in groups for zone in group}
                    settings['extra_reports'] = sorted(extra.union(settings['extra_reports']))
            compile_schedule(spec_ir.extras, ops, expected)
        return CompiledTransactionPlan(spec_ir, patch, ops, expected, evaluate_precheck(spec_ir, {}), areas)
    if {"velocity_m_s", "mass_flow_kg_s"} <= patch.keys():
        conflict = evaluate_precheck(spec_ir, patch, boundary_areas=areas, strict_missing_areas=strict_missing_areas)
        return CompiledTransactionPlan(spec_ir, dict(patch), [], {}, conflict, areas)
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
    if spec_ir.extras.get("schema_version") == 2:
        physics = spec_ir.extras["physics"]
        required = {"turbulence_model": physics["turbulence"], "energy_enabled": physics["energy"]}
        for key, value in required.items():
            if key in normalized and normalized[key] != value:
                raise ValueError(f"{key} conflicts with frozen physics")
        roles = {b["zone"]: role for role, b in spec_ir.extras["bindings"].items()}
        for op in ops:
            if op.boundary is None:
                continue
            role = roles.get(op.boundary)
            if role is None or any(spec_ir.extras["boundaries"][role].get(k) != v for k, v in op.params.items()):
                raise ValueError(f"boundary {op.boundary} conflicts with frozen role or condition")
    precheck = evaluate_precheck(spec_ir, normalized, boundary_areas=areas, strict_missing_areas=strict_missing_areas)
    if precheck["overall_verdict"] == Verdict.BLOCKED.value:
        ops = []
    return CompiledTransactionPlan(spec_ir, normalized, ops, dict(normalized), precheck, areas)
