"""Replay host-bound solver observations for independent capability receipts."""
from __future__ import annotations

import json
import math
from pathlib import Path

from omp_platform.post.solve_evidence import evidence_check, verified_solution
from omp_platform.security import atomic_write_json
from omp_platform.spec_identity import identity_fields
from omp_platform.store import RunStore
from omp_platform.tx.capabilities import extract_spec_capabilities, get_capability
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT

_COMPLETE = MECHANICAL_MAX_VERDICT.value

# Historical rows only required the Mach number. Keep them available for re-audit.
FAR_FIELD_READBACKS = {"boundary_pressure_far_field", "far_field_flux_audit"}
FAR_FIELD_CONTRACT = "freestream-v2"

# Only measured operations can be added to the profile. A successful setup
# alone cannot establish flux closure or time integration.
READBACKS = {
    "mesh_scale_mm_to_m": "native coordinate bounds before and after scaling and in a fresh solver",
    "solver_pressure_based": "pressure-based solver",
    "time_steady": "steady time mode and replayed joint convergence",
    "thermal_energy": "energy enabled",
    "turbulence_laminar": "laminar model",
    "turbulence_sst_k_omega": "k-omega model and SST variant",
    "turbulence_k_epsilon_realizable": "k-epsilon model and realizable variant",
    "density_constant": "constant law and density",
    "viscosity_constant": "constant law and viscosity",
    "species_transport": "species transport model",
    "species_volumetric_reactions": "volumetric reactions and turbulence-chemistry model",
    "boundary_velocity_inlet": "all velocity inlet types and speeds",
    "boundary_mass_flow_inlet": "all mass flow inlet types and rates",
    "boundary_pressure_outlet": "all pressure outlet types and gauge pressures",
    "boundary_symmetry": "symmetry boundary type",
    "boundary_axis": "axis boundary type",
    "wall_stationary_no_slip": "stationary wall motion and no slip",
    "solver_density_based": "solver",
    "turbulence_spalart_allmaras": "turbulence",
    "density_ideal_gas": "density_law",
    "energy_viscous_heating": "active viscous heating controls at setup, stage checks and final reload",
    "viscosity_sutherland": "viscosity law and coefficients",
    "boundary_pressure_far_field": "Mach, gauge pressure, direction, temperature and prescribed turbulence",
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


def _boundary_matches(bc, field, actual):
    from .backends.shared_expressions import boundary_value
    expected = bc.get(field)
    return _matches(actual, expected) or (isinstance(expected, str) and actual == boundary_value(bc, field))


def _far_field_matches(spec, bc, zone, obs):
    prefix = zone + "."
    ideal_gas_ok = obs.get("density_law") == "ideal-gas"
    if not ideal_gas_ok and spec.get("schema_version") == 3 and bc.get("region") in (spec.get("regions") or {}):
        mat_role = spec["regions"][bc["region"]].get("material")
        ideal_gas_ok = obs.get(f"materials.{mat_role}.density_law") == "ideal-gas"
    if (obs.get("energy") is not True or not ideal_gas_ok
            or not all(_boundary_matches(bc, field, obs.get(prefix + field))
                       for field in ("mach_number", "gauge_pressure_pa", "temperature_k"))):
        return False
    direction = bc.get("flow_direction")
    dim = spec["source"]["dimension"]
    name = prefix + "flow_direction"
    # PyFluent exposes either a list node or a set of per-axis nodes.
    axes = {k for k in obs if k.startswith(name + "_")}
    if axes:
        if name in obs or axes != {f"{name}_{i}" for i in range(dim)}:
            return False
        actual = [obs[f"{name}_{i}"] for i in range(dim)]
    else:
        actual = obs.get(name)
    if not _vector_matches(actual, direction, dim):
        return False
    params = ("turbulence_intensity", "viscosity_ratio", "hydraulic_diameter_m")
    requested = {key for key in params if key in bc}
    if not requested:
        return spec["physics"].get("turbulence") == "laminar"
    method = obs.get(prefix + "turbulence")
    if not isinstance(method, str) or not all(_matches(obs.get(prefix + k), bc[k]) for k in requested):
        return False
    method = method.lower()
    if requested == {"viscosity_ratio"}:
        return "intensity" not in method and "viscosity" in method and "ratio" in method
    scale = "viscosity" if "viscosity_ratio" in requested else "hydraulic"
    return len(requested) == 2 and "turbulence_intensity" in requested and "intensity" in method and scale in method


def _far_field_flux_matches(spec, receipt, check):
    from omp_platform.tx.far_field import far_field_mass_flux

    ref = check["balance"].get("reference_mass_flux_kg_s")
    if (type(ref) not in (int, float) or not math.isfinite(ref) or ref <= 0
            or not math.isclose(ref, far_field_mass_flux(spec), rel_tol=1e-12)):
        return False
    for zone, port in check["ports"].items():
        incoming, outgoing, net = (port.get(k + "_kg_s") for k in ("incoming", "outgoing", "net"))
        reported = receipt.get("fluxes", {}).get(zone, {}).get("mass_flow_kg_s")
        if (not all(type(x) in (int, float) and math.isfinite(x) for x in (incoming, outgoing, net, reported))
                or min(incoming, outgoing) < 0 or not math.isfinite(incoming + outgoing)
                or not math.isclose(net, reported, rel_tol=1e-6, abs_tol=1e-12)
                or not math.isclose(net, incoming - outgoing, rel_tol=1e-8,
                                    abs_tol=max(1e-12, (incoming + outgoing) * 1e-12))):
            return False
    return True


def _regional_wall_matches(bc, zone, obs):
    # Regional wall snapshots use the thermal selector and its values in place of .kind.
    for mode, fields in (("Heat Flux", ("heat_flux_w_m2",)), ("Temperature", ("temperature_k",)),
                         ("Convection", ("heat_transfer_coefficient_w_m2_k", "ambient_temperature_k"))):
        if fields[0] in bc:
            return obs.get(zone + ".thermal") == mode and all(
                _boundary_matches(bc, field, obs.get(zone + "." + field)) for field in fields)
    return False


def _keys(spec, receipt, check):
    from .backends.shared_expressions import boundary_value
    allowed = {get_capability(c).qualification_key for c in extract_spec_capabilities(spec)}
    methods = receipt["methods"]
    audit = (methods.get("settings_audit") or [{}])[-1]
    if audit.get("phase") != "final_reload" or not audit.get("observed_setup"):
        raise ValueError("missing_reloaded_settings")
    obs = audit["observed_setup"]
    verified = set()
    if "mesh_scale_mm_to_m" in allowed and methods.get("fresh_solver_reload") is True:
        from .backends.meshing import verify_scaled_grid
        verify_scaled_grid(methods["native_check"], spec["source"]["dimension"])
        verified.add("mesh_scale_mm_to_m")
    for key, field, target in (
        ("solver_pressure_based", "solver", "pressure-based"),
        ("turbulence_laminar", "turbulence", "laminar"),
        ("species_transport", "species", "species-transport"),
        ("solver_density_based", "solver", spec["physics"]["solver"]),
        ("turbulence_spalart_allmaras", "turbulence", "spalart-allmaras"),
        ("density_ideal_gas", "density_law", "ideal-gas"),
    ):
        if obs.get(field) == target:
            verified.add(key)
    if obs.get("energy") is True:
        verified.add("thermal_energy")
    if obs.get("turbulence") == "k-omega" and obs.get("k_omega_model") == "sst":
        verified.add("turbulence_sst_k_omega")
    if obs.get("turbulence") == "k-epsilon" and obs.get("k_epsilon_model") == "realizable":
        verified.add("turbulence_k_epsilon_realizable")
    mixture = spec.get("fluid", {}).get("fluent_database_mixture")
    if ("species_transport" in verified and obs.get("volumetric_reactions") is True
            and "thermal_energy" in verified and isinstance(mixture, str) and mixture.strip()
            and obs.get("mixture_material") == mixture
            and obs.get("turb_chem_interaction") == spec["physics"].get("reactions")):
        verified.add("species_volumetric_reactions")
    for field, key in (("density_kg_m3", "density_constant"), ("viscosity_pa_s", "viscosity_constant")):
        if obs.get(field + ".option") == "constant" and _matches(obs.get(field), spec.get("fluid", {}).get(field)):
            verified.add(key)
    if obs.get("time") == "steady" and any(
        s.get("convergence") == _COMPLETE and s["plan"]["mode"] == "steady" for s in check.get("stages", [])
    ):
        verified.add("time_steady")
    has_ideal_gas_obs = obs.get("density_law") == "ideal-gas" or (
        spec.get("schema_version") == 3
        and any(obs.get(f"materials.{role}.density_law") == "ideal-gas" for role in (spec.get("materials") or {}))
    )
    if (spec["physics"].get("viscous_heating") and obs.get("solver") == "pressure-based"
            and has_ideal_gas_obs and obs.get("energy") is True):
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
    if (obs.get("viscosity_law") == "sutherland"
            and obs.get("sutherland.option") == suth.get("option", "three-coefficient-method") and all(
        _matches(obs.get("sutherland." + name), suth.get(field))
        for name, field in (("reference_temperature", "reference_temperature_k"),
                            ("reference_viscosity", "reference_viscosity_pa_s"),
                            ("effective_temperature", "effective_temperature_k"))
    )):
        verified.add("viscosity_sutherland")
    boundary_checks = {}
    fields = {"velocity-inlet": "velocity_m_s", "mass-flow-inlet": "mass_flow_kg_s",
              "pressure-outlet": "gauge_pressure_pa", "pressure-inlet": "total_pressure_pa"}
    for role, bc in spec["boundaries"].items():
        zone = spec["bindings"][role]["zone"]
        kind = bc["kind"]
        if spec.get("schema_version") == 3 and kind == "wall":
            if obs.get(zone + ".kind", kind) != kind or not _regional_wall_matches(bc, zone, obs):
                raise ValueError("boundary_readback_mismatch")
            if spec["regions"][bc["region"]]["kind"] != "fluid":
                continue
        elif obs.get(zone + ".kind") != kind:
            raise ValueError("boundary_readback_mismatch")
        key = "boundary_" + kind.replace("-", "_")
        if kind == "pressure-far-field":
            boundary_checks.setdefault(key, []).append(_far_field_matches(spec, bc, zone, obs))
        elif kind in fields:
            field = fields[kind]
            actual = obs.get(zone + "." + field)
            boundary_checks.setdefault(key, []).append(_boundary_matches(bc, field, actual))
        elif kind in ("symmetry", "axis"):
            verified.add(key)
        elif (kind == "wall" and bc.get("wall_motion", "stationary") == "stationary"
              and bc.get("shear_condition", "no-slip") == "no-slip" and not any(bc.get("wall_velocity_m_s") or ())):
            boundary_checks.setdefault("wall_stationary_no_slip", []).append(
                obs.get(zone + ".shear") == "No Slip" and obs.get(zone + ".wall_motion") == "Stationary Wall")
        velocity = bc.get("wall_velocity_m_s")
        if velocity and any(velocity):
            boundary_checks.setdefault("wall_moving_momentum", []).append(
                obs.get(zone + ".wall_motion") == "Moving Wall" and all(
                    _matches(obs.get(f"{zone}.velocity_{i}"), v) for i, v in enumerate(velocity)))
        stress = bc.get("shear_stress_pa")
        if stress:
            boundary_checks.setdefault("wall_specified_shear", []).append(
                obs.get(zone + ".shear") == "Specified Shear" and all(
                    _matches(obs.get(f"{zone}.shear_stress_{i}"), v) for i, v in enumerate(stress)))
    verified.update(key for key, matches in boundary_checks.items() if all(matches))
    verified.update(_measurement_keys(spec, obs, methods, check))
    expressions = spec.get("named_expressions") or {}
    if expressions and all(obs.get("named_expression." + name) == expr["definition"]
                           for name, expr in expressions.items()):
        verified.add("named_expression_readback")
    for stage in spec["solution"]["stages"]:
        for role, update in stage.get("boundary_updates", {}).items():
            for field, meta in update.get("expressions", {}).items():
                zone = spec["bindings"][role]["zone"]
                if (meta.get("type") == "sinusoidal" and isinstance(update.get(field), str)
                        and obs.get(zone + "." + field) == boundary_value(update, field)):
                    verified.add("bc_sinusoidal_expression")
    ports = check.get("ports") or {}
    expected_ports = [spec["bindings"][role]["zone"] for role, bc in spec["boundaries"].items()
                      if bc["kind"] in fields or bc["kind"] == "pressure-far-field"]
    if (check["balance"]["overall_verdict"] == _COMPLETE and ports
            and len(ports) == len(expected_ports) and set(ports) == set(expected_ports)
            and all(p.get("matches") is True for p in ports.values())):
        verified.add("flux_audit")
        if "boundary_pressure_far_field" in verified and _far_field_flux_matches(spec, receipt, check):
            verified.add("far_field_flux_audit")
    if check["verdict"] == _COMPLETE and any(s.get("mode") == "transient" for s in receipt["stages"]):
        verified.update(("solve_transient_dual_time", "transient_conservation_audit"))
        changes = list(methods.get("stage_transitions", []))
        source = spec.get("source") or {}
        if (source.get("kind") == "case_data" and source.get("data_sha256")
                and spec["solution"].get("initialization") == "resume"
                and "steady_to_transient" in source.get("allowed_transitions", [])):
            changes.extend(methods.get("restart_transitions", []))
        if obs.get("time") in ("unsteady-1st-order", "unsteady-2nd-order") and any(
                t.get("transition") == "steady_to_transient" and t.get("before") == "steady"
                and t.get("after") == obs["time"] for t in changes):
            verified.add("stage_steady_to_transient")
    if spec.get("schema_version") == 3:
        verified.update(_regional_keys(spec, obs, check))
    return sorted(verified & allowed)


def _vector_matches(actual, expected, size):
    return (isinstance(actual, (tuple, list)) and isinstance(expected, (tuple, list))
            and len(actual) == len(expected) == size
            and all(_matches(a,b) for a,b in zip(actual,expected,strict=True)))


def _measurement_keys(spec, obs, methods, check):
    """Require every requested report of a given kind, including the declared unit."""
    from omp_platform.tx.measurements import COEFFICIENT_QUANTITIES, measurement_contract, measurement_report_matches

    results = {}
    for name, config in spec.get("measurements", {}).items():
        kind = config["kind"]
        report = obs.get(kind + "_reports", {}).get(name, {})
        zones = sorted(report.get("zones", []))
        value = methods.get("measurements", {}).get(name)
        _, unit = measurement_contract(config)
        valid = (measurement_report_matches(config, report)
                 and type(value) in (int, float) and math.isfinite(value)
                 and methods.get("measurement_units", {}).get(name) == unit)
        if config.get("entity_group"):
            group = spec.get("resolved_entity_groups", {}).get(config["entity_group"], {})
            results.setdefault("entity_selector_freeze", []).append(valid and zones == sorted(group.get("zones", [])))
        if kind == "volume":
            valid = valid and methods.get("fresh_solver_reload") is True
        if kind == "force":
            if config["quantity"] not in COEFFICIENT_QUANTITIES:
                continue
            moment = config["quantity"] == "moment_coefficient"
            refs = spec.get("reference_values") or {}
            required = {"area_m2", "density_kg_m3", "velocity_m_s"}
            if moment:
                required.add("length_m")
            observed_refs = obs.get("reference_values") or {}
            valid = (valid and report.get("scaled") is True and required <= refs.keys()
                     and all(_matches(observed_refs.get(k), v) for k,v in refs.items() if v is not None)
                     and all(refs[k] is not None for k in required))
            kind = "force_coefficient"
        results.setdefault("measurement_" + kind, []).append(valid and check["verdict"] != "FAIL")
    return {key for key,rows in results.items() if all(rows)}


def region_model_checks(spec, obs):
    """One good cell zone cannot qualify other zones with missing or changed settings."""
    dim = spec.get("source", {}).get("dimension")
    outcomes = {}
    seen = set()
    for role, region in spec["regions"].items():
        if region.get("mrf") is None and region.get("porous") is None:
            continue
        zone = spec["region_bindings"][role]
        if not zone or zone in seen or region["kind"] != "fluid":
            raise ValueError("invalid_region_model_binding")
        seen.add(zone)
        if (cfg := region.get("mrf")) is not None:
            prefix = zone + ".mrf."
            omega = obs.get(prefix+"omega_rad_s")
            matched = (type(dim) is int and dim == 3 and spec["physics"].get("time_mode") == "steady"
                       and obs.get(prefix+"enable") is True
                       and _matches(omega, cfg["omega_rad_s"])
                       and omega != 0 and math.isclose(omega, cfg["omega_rad_s"], rel_tol=1.e-8)
                       and all(_vector_matches(obs.get(prefix+k), cfg[k], 3) for k in ("axis","origin_m")))
            outcomes.setdefault("regional_mrf", []).append(matched)
        if (cfg := region.get("porous")) is not None:
            prefix = zone + ".porous."
            matched = (type(dim) is int and dim in (2,3) and obs.get(prefix+"enable") is True
                       and (cfg.get("laminar_zone") is None or obs.get(prefix+"laminar") is cfg["laminar_zone"])
                       and all(_vector_matches(obs.get(prefix+k), cfg[k], dim)
                               for k in ("viscous_resistance_1_m2","inertial_resistance_1_m")))
            outcomes.setdefault("regional_porous", []).append(matched)
    return {key:all(rows) for key,rows in outcomes.items()}


def _regional_keys(spec, obs, check):
    """Match each regional feature to a readback from the independently assessed run."""
    keys = set()
    if obs.get("conduction.equations") and obs.get("energy") is True:
        keys.add("regional_conduction")
    if obs.get("gravity.enable") is True and obs.get("gravity.components") == spec["physics"].get("gravity_m_s2"):
        keys.add("regional_gravity")
    if obs.get("radiation") in ("p1", "discrete-ordinates"):
        keys.add("regional_radiation_p1" if obs["radiation"] == "p1" else "regional_radiation_do")
    pairs = spec.get("periodic_pairs") or {}
    if pairs and all(obs.get(f"periodic.{role}.zone") == pair["zone"]
                     and obs.get(f"periodic.{role}.type") == pair["periodic_type"] for role, pair in pairs.items()):
        keys.add("regional_periodic")
    if check["verdict"] == _COMPLETE and spec.get("closed_sections"):
        keys.add("closed_section_audit")
    keys.update(key for key, matched in region_model_checks(spec, obs).items() if matched)
    for name, mat in spec["materials"].items():
        if mat["kind"] == "mixture":
            mixture_name = mat.get("fluent_database_mixture")
            if (obs.get("species") == "species-transport" and obs.get("volumetric_reactions") is True
                    and obs.get("energy") is True and isinstance(mixture_name, str) and mixture_name.strip()
                    and obs.get("mixture_material") == mixture_name
                    and obs.get("turb_chem_interaction") == spec["physics"].get("reactions")):
                keys.add("species_volumetric_reactions")
            if mat.get("density_law") == "ideal-gas" and obs.get(f"materials.{name}.density_law") == "ideal-gas":
                keys.add("density_ideal_gas")
            continue
        if mat["kind"] != "fluid":
            continue
        if mat.get("density_law") == "ideal-gas" and obs.get(f"materials.{name}.density_law") == "ideal-gas":
            keys.add("density_ideal_gas")
        if mat.get("viscosity_law") == "sutherland":
            suth = mat.get("sutherland") or {}
            mp = f"materials.{name}."
            if (obs.get(mp + "viscosity_law") == "sutherland"
                    and obs.get(mp + "sutherland.option") == suth.get("option", "three-coefficient-method")
                    and all(
                        _matches(obs.get(mp + "sutherland." + sub), suth.get(field))
                        for sub, field in (
                            ("reference_temperature", "reference_temperature_k"),
                            ("reference_viscosity", "reference_viscosity_pa_s"),
                            ("effective_temperature", "effective_temperature_k"),
                        )
                    )):
                keys.add("viscosity_sutherland")
        for field, key in (("density_kg_m3", "density"), ("viscosity_pa_s", "viscosity")):
            prefix = f"materials.{name}.{field}"
            law = obs.get(prefix + ".option")
            value = mat.get(field)
            if law == "constant" and _matches(obs.get(prefix), value):
                keys.add(key + "_constant")
            if isinstance(value, dict) and value.get("model") == law:
                if law == "piecewise-linear" and value.get("data") and obs.get(prefix) == value["data"]:
                    keys.add(key + "_piecewise_linear")
                if law == "boussinesq" and all(_matches(obs.get(prefix + "." + k), value.get(k)) for k in
                        ("reference_density_kg_m3", "thermal_expansion_1_k", "operating_temperature_k")):
                    keys.add("regional_boussinesq")
    return keys


def _replay(store, binding, *, delegated=False):
    job = store.get_kv("solve_job") or {}
    if job.get("state") != "completed":
        raise ValueError("missing_independent_solve_qualification")
    method = store.qualification_method(job)
    allowed = ("autonomous", "oob-tty", "oob-hmac-token", "oob-cli") if delegated else ("autonomous", "oob-tty", "oob-hmac-token")
    if method not in allowed:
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
    ops = req["compiled_ops"]
    restart = spec["source"].get("kind") == "case_data"
    expected = "verify_setup" if restart else "configure_flow"
    if restart:
        from omp_platform.tx import compute_preview_sha256
        frozen = spec["source"]
        payload = dict(req, layer="solve", run_id=store.run_dir.name, spec_sha256=anchor["spec_sha256"])
        loads = [op["params"] for op in ops if op["op_type"] == "load_case_data"]
        if (legacy or len(loads) != 1 or not frozen.get("data_sha256")
                or spec["solution"].get("initialization") != "resume"
                or any(loads[0].get(k) != frozen[k] for k in ("sha256", "data_sha256", "dimension"))
                or any(op["op_type"] in ("initialize", "load_mesh", "load_case") for op in ops)
                or compute_preview_sha256(payload) != tx["preview_sha256"]):
            raise ValueError("unverified_restart_import")
    setup = [op["params"] for op in ops if op["op_type"] in ("configure_flow", "verify_setup")]
    if (not any(op["op_type"] == expected for op in ops)
            or restart and setup[0].get("allowed_transitions", []) != frozen.get("allowed_transitions", [])):
        raise ValueError("frozen_setup_mismatch")
    conditions = {spec["bindings"][role]["zone"]: bc for role, bc in spec["boundaries"].items()}
    from omp_platform.tx.execution_plan import attach_reports
    reports = {}
    attach_reports(reports, spec)
    if (len(setup) != 1 or setup[0]["material"] != spec["fluid"] or setup[0]["conditions"] != conditions
            or setup[0].get("physics") != spec.get("physics")
            or any(setup[0].get(k) != reports.get(k) for k in
                   ("measurements", "resolved_entity_groups", "reference_values", "named_expressions"))):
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
                **identity_fields(anchor), case_verdict=check["verdict"],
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
                if key in FAR_FIELD_READBACKS:
                    row["readback_contract"] = FAR_FIELD_CONTRACT
                previous[result["dimension"], key] = row
        atomic_write_json(lock.with_name("operation-evidence.json"), dict(**binding, operations=list(previous.values())))
    return dict(scope="operation_readback", published=publish, results=results)
