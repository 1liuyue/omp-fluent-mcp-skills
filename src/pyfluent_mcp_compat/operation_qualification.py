"""Replay host-bound solver observations for independent capability receipts."""
from __future__ import annotations

import json
import math
from pathlib import Path

from omp_platform.post.solve_evidence import evidence_check, verified_solution
from omp_platform.security import atomic_write_json
from omp_platform.store import RunStore
from omp_platform.tx.capabilities import extract_spec_capabilities, get_capability
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT

_COMPLETE = MECHANICAL_MAX_VERDICT.value

# Only measured operations can be added to the profile. A successful setup
# alone cannot establish flux closure or time integration.
READBACKS = {
    "mesh_scale_mm_to_m": "native coordinate bounds before and after scaling and in a fresh solver",
    "solver_density_based": "solver",
    "turbulence_spalart_allmaras": "turbulence",
    "density_ideal_gas": "density_law",
    "energy_viscous_heating": "active viscous heating controls at setup, stage checks and final reload",
    "viscosity_sutherland": "viscosity law and coefficients",
    "boundary_pressure_far_field": "boundary type and Mach number",
    "boundary_pressure_inlet": "boundary type and total pressure",
    "wall_moving_momentum": "wall motion and velocity components",
    "wall_specified_shear": "specified shear and stress components",
    "measurement_force_coefficient": "force report, reference values and finite coefficient",
    "measurement_surface": "surface report and finite result",
    "measurement_volume": "volume report, cell zones and finite result",
    "entity_selector_freeze": "resolved zones and report zones",
    "far_field_flux_audit": "far-field balance and independent surface integral",
    "flux_audit": "balance and independent port integrals",
    "solve_transient_dual_time": "time history, step count and inner convergence",
    "stage_steady_to_transient": "time-mode transition and transient history",
    "named_expression_readback": "named expression definition",
    "bc_sinusoidal_expression": "sinusoidal boundary expression",
    "transient_conservation_audit": "storage and flux balance",
}


def _matches(actual, expected):
    return (type(actual) in (int, float) and type(expected) in (int, float)
            and math.isfinite(actual) and math.isfinite(expected)
            and math.isclose(actual, expected, rel_tol=1e-8, abs_tol=1e-12))


def _keys(spec, receipt, check):
    from .backends.shared_expressions import boundary_value
    allowed = {get_capability(c).qualification_key for c in extract_spec_capabilities(spec)}
    methods = receipt["methods"]
    audit = methods["settings_audit"][-1]
    if audit.get("phase") != "final_reload" or not audit.get("observed_setup"):
        raise ValueError("missing_reloaded_settings")
    obs = audit["observed_setup"]
    verified = set()
    if "mesh_scale_mm_to_m" in allowed and methods.get("fresh_solver_reload") is True:
        from .backends.meshing import verify_scaled_grid
        verify_scaled_grid(methods["native_check"], spec["source"]["dimension"])
        verified.add("mesh_scale_mm_to_m")
    for key, field, target in (
        ("solver_density_based", "solver", spec["physics"]["solver"]),
        ("turbulence_spalart_allmaras", "turbulence", "spalart-allmaras"),
        ("density_ideal_gas", "density_law", "ideal-gas"),
    ):
        if obs.get(field) == target:
            verified.add(key)
    if (spec["physics"].get("viscous_heating") and obs.get("solver") == "pressure-based"
            and obs.get("density_law") == "ideal-gas" and obs.get("energy") is True):
        controls = obs.get("energy_options") or {}
        audits = methods["settings_audit"]
        required = {"post_model_setup", "final_reload"}
        for i, _ in enumerate(spec["solution"]["stages"]):
            required.update((f"stage_{i}_start", f"stage_{i}_end"))
        if ({"viscous_heating", "viscous_dissipation"}.intersection(controls)
                and all(value is True for value in controls.values())
                and required <= {a.get("phase") for a in audits}
                and all(a["observed_setup"].get("energy_options") == controls for a in audits)
                and all(row.get("energy_options") == controls for stage in receipt.get("stages", [])
                        if stage.get("mode") == "transient" for row in stage["batches"])):
            verified.add("energy_viscous_heating")
    suth = spec.get("fluid", {}).get("sutherland") or {}
    if obs.get("viscosity_law") == "sutherland" and all(
        _matches(obs.get("sutherland." + name), suth.get(field))
        for name, field in (("reference_temperature", "reference_temperature_k"),
                            ("reference_viscosity", "reference_viscosity_pa_s"),
                            ("effective_temperature", "effective_temperature_k"))
    ):
        verified.add("viscosity_sutherland")
    for role, bc in spec["boundaries"].items():
        zone = spec["bindings"][role]["zone"]
        if obs.get(zone + ".kind") != bc["kind"]:
            raise ValueError("boundary_readback_mismatch")
        for kind, field, key in (("pressure-far-field", "mach_number", "boundary_pressure_far_field"),
                                 ("pressure-inlet", "total_pressure_pa", "boundary_pressure_inlet")):
            if bc["kind"] == kind and _matches(obs.get(zone + "." + field), bc.get(field)):
                verified.add(key)
        velocity = bc.get("wall_velocity_m_s")
        if velocity and obs.get(zone + ".wall_motion") == "Moving Wall" and all(
            _matches(obs.get(f"{zone}.velocity_{i}"), v) for i, v in enumerate(velocity)
        ):
            verified.add("wall_moving_momentum")
        stress = bc.get("shear_stress_pa")
        if stress and obs.get(zone + ".shear") == "Specified Shear" and all(
            _matches(obs.get(f"{zone}.shear_stress_{i}"), v) for i, v in enumerate(stress)
        ):
            verified.add("wall_specified_shear")
    for name, config in spec.get("measurements", {}).items():
        value = methods.get("measurements", {}).get(name)
        if type(value) not in (int, float) or not math.isfinite(value):
            continue
        report = obs.get(config["kind"] + "_reports", {}).get(name, {})
        zones = sorted(report.get("zones", []))
        group = spec.get("resolved_entity_groups", {}).get(config.get("entity_group"), {})
        if zones and zones == sorted(group.get("zones", [])) == sorted(config.get("zones", [])):
            verified.add("entity_selector_freeze")
        if (check["verdict"] != "FAIL" and config["kind"] == "force" and zones and zones == sorted(config.get("zones", []))
                and config["quantity"] in ("drag_coefficient", "lift_coefficient")
                and report.get("quantity") == config["quantity"] and report.get("scaled") is True
                and obs.get("reference_values")):
            verified.add("measurement_force_coefficient")
        if check["verdict"] != "FAIL" and config["kind"] in ("surface", "volume") and zones:
            from omp_platform.tx.measurements import measurement_contract
            expected, unit = measurement_contract(config)
            if ((config["kind"] != "volume" or methods.get("fresh_solver_reload") is True)
                    and zones == sorted(config.get("zones", [])) and all(report.get(k) == v for k, v in expected.items())
                    and methods.get("measurement_units", {}).get(name, unit if config["kind"] == "surface" else None) == unit):
                verified.add("measurement_" + config["kind"])
    for name, expr in spec.get("named_expressions", {}).items():
        if obs.get("named_expression." + name) == expr["definition"]:
            verified.add("named_expression_readback")
    for stage in spec["solution"]["stages"]:
        for role, update in stage.get("boundary_updates", {}).items():
            for field, meta in update.get("expressions", {}).items():
                zone = spec["bindings"][role]["zone"]
                if (meta.get("type") == "sinusoidal" and isinstance(update.get(field), str)
                        and obs.get(zone + "." + field) == boundary_value(update, field)):
                    verified.add("bc_sinusoidal_expression")
    ports = check.get("ports") or {}
    if (check["balance"]["overall_verdict"] == _COMPLETE and ports
            and all(p.get("matches") is True for p in ports.values())):
        verified.add("flux_audit")
        if "boundary_pressure_far_field" in verified:
            verified.add("far_field_flux_audit")
    if check["verdict"] == _COMPLETE and any(s.get("mode") == "transient" for s in receipt["stages"]):
        verified.update(("solve_transient_dual_time", "transient_conservation_audit"))
        if any(t.get("transition") == "steady_to_transient" and t.get("before") == "steady"
               and t.get("after") == obs.get("time") for t in methods.get("stage_transitions", [])):
            verified.add("stage_steady_to_transient")
    return sorted(verified & allowed)


def _replay(store, binding, *, delegated=False):
    job = store.get_kv("solve_job") or {}
    if job.get("state") != "completed":
        raise ValueError("missing_independent_solve_qualification")
    method = store.qualification_method(job)
    if method not in ("oob-tty", "oob-hmac-token") and not (delegated and method == "oob-cli"):
        raise ValueError("missing_independent_solve_qualification")
    receipt, source = verified_solution(store, verify_fields=True)
    anchor = store.verify_spec_snapshot_integrity()
    spec = anchor["spec"]
    if (not anchor["ok"] or not anchor["anchored"] or spec.get("schema_version") != 2 or "udf" in spec
            or receipt.get("setup_verified") is not True):
        raise ValueError("verified_single_fluid_setup_required")
    tx = next(t for t in store.list_transactions() if t["tx_id"] == source["tx_id"])
    req = json.loads(tx["request_json"])
    host = req["context"]["capabilities"]
    dim = spec["source"]["dimension"]
    # Older segmented job envelopes predate backend and snapshot hashes.
    # Require their committed parts and the exact bound setup below.
    legacy = ("backend" not in req and "snapshot_sha256" not in req
              and any(t["status"] == "committed" and t["idempotency_key"].startswith(job["job_id"] + ":part:")
                      for t in store.list_transactions()))
    if (req["patch"] != {"solve_spec": True} or job["preview_sha256"] != tx["preview_sha256"]
            or tx["idempotency_key"] != job["job_id"] or tx["tx_id"] != job.get("detail")
            or (not legacy and (req.get("backend") != "pyfluent-24.2.0"
                                or req.get("snapshot_sha256") != anchor["snapshot_file_sha256"]))
            or host["dimension"] != dim or host["mode"] != "solver"
            or any(host.get(k) != v for k, v in binding.items())):
        raise ValueError("different_host_or_solve")
    setup = [op["params"] for op in req["compiled_ops"] if op["op_type"] == "configure_flow"]
    conditions = {spec["bindings"][role]["zone"]: bc for role, bc in spec["boundaries"].items()}
    if (len(setup) != 1 or setup[0]["material"] != spec["fluid"] or setup[0]["conditions"] != conditions
            or any(setup[0].get(k) != spec.get(k) for k in
                   ("physics", "measurements", "resolved_entity_groups", "reference_values", "named_expressions"))):
        raise ValueError("frozen_setup_mismatch")
    check = evidence_check(store, spec)
    if method == "oob-cli" and (legacy or check["verdict"] != _COMPLETE or check["balance"]["overall_verdict"] != _COMPLETE):
        raise ValueError("delegated_qualification_requires_complete_solver_evidence")
    keys = _keys(spec, receipt, check)
    if "mesh_scale_mm_to_m" in keys:
        loads = [op["params"] for op in req["compiled_ops"] if op["op_type"] == "load_mesh"]
        if (len(loads) != 1 or loads[0].get("scale_factor") != .001
                or loads[0].get("sha256") != spec["source"]["sha256"] or loads[0].get("dimension") != dim):
            raise ValueError("unverified_scaled_mesh_import")
    if not keys:
        raise ValueError("no_independent_operation_evidence")
    return dict(run_id=store.get_run_meta(flush_projections=False)["run_id"], tx_id=source["tx_id"],
                dimension=dim, mode="solver", tested_utc=source["recorded_utc"], live_solve=True, approval_method=method,
                readback_verified=True, receipt_sha256=source["receipt_sha256"],
                physical_sha256=anchor["physical_sha256"], case_verdict=check["verdict"],
                flux_verdict=check["balance"]["overall_verdict"], operations=keys)


def qualify_operations(lock: Path, runs: list[Path], *, publish=False, delegated=False):
    """Publish only cold-read operations. Never promote a case verdict."""
    from .profile import _profile_inspection
    check, previous = _profile_inspection(lock, lock.with_name("expected-tools.json"))
    if (not runs or check["verdict"] != _COMPLETE or
            check["operation_evidence"]["reason"] not in ("binding_matched", "operation_evidence_missing")):
        raise ValueError("matching_host_profile_and_explicit_runs_required")
    binding = {k: check[k] for k in ("profile_sha256", "pyfluent_version", "build_id")}
    results = [_replay(RunStore(path), binding, delegated=delegated) for path in runs]
    if publish:
        for result in results:
            for key in result["operations"]:
                existing = previous.get((result["dimension"], key))
                if existing and result["approval_method"] == "oob-cli" and existing.get("approval_method") != "oob-cli":
                    continue
                row = {k: v for k, v in result.items() if k != "operations"}
                row["operation"] = key
                previous[result["dimension"], key] = row
        atomic_write_json(lock.with_name("operation-evidence.json"), dict(**binding, operations=list(previous.values())))
    return dict(scope="operation_readback", published=publish, results=results)
