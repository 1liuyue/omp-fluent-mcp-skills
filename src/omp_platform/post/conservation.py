"""Offline v4 balances. All rates are signed inward except storage (accumulation).

Evidence is keyed by clause. Each row has fluxes (role -> rate), optional
sources (source name -> integrated rate), storage and mesh_flux (ALE correction).
Rates are for the reference depth. Absolute tolerances use physical SI units. Relative limits are additional constraints.
Interface rows are keyed by contact role with two signed rates, a and b.
Species, element and interphase rows are keyed by constituent or transfer pair.
"""
from __future__ import annotations

import math

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("missing_or_nonfinite")
    return value


def _terms(values, required=None):
    if not isinstance(values, dict) or not values or (required is not None and values.keys() != required):
        raise ValueError("incomplete_terms")
    return [_number(v) for v in values.values()]


def _balance(name, row, spec, component=None):
    energy = name.startswith(("energy", "ale-energy"))
    family = "energy" if energy else "mass"
    if name in ("species-mass", "element-balance"):
        family = "species"
    excluded = {"symmetry", "axis", "fan", "porous-jump"}
    if not energy:
        excluded.add("wall")
    ports = {k for k, bc in spec["expanded_boundaries"].items() if bc["kind"] not in excluded}
    sources = {k for k, src in spec["sources"].items() if src["kind"] == family
               and (component is None or src.get("species") == component)}
    if isinstance(row, dict) and "closed_domain" in row:
        if (name == "mass" and not ports and not sources and spec["physics"]["flow"]["time_mode"] != "transient"
                and row["closed_domain"] is True and row == {"fluxes": {}, "closed_domain": True}):
            return 0.
        raise ValueError("invalid_closed_domain")
    if not isinstance(row, dict) or row.keys() - {"fluxes", "sources", "storage", "mesh_flux"}:
        raise ValueError("invalid_balance")
    if name == "particle-mass":
        terms = _terms(row["fluxes"])
        if "injected" not in row["fluxes"] or len(terms) < 2:
            raise ValueError("missing_particle_fate")
    elif not ports and row.get("fluxes") == {} and ("sources" in row or "storage" in row):
        terms = []
    else:
        terms = _terms(row["fluxes"], ports)
    if component is not None and "sources" in row and not sources:
        raise ValueError("unexpected_species_source")
    if sources or "sources" in row:
        terms.extend(_terms(row["sources"], sources or None))
    if name.endswith("-storage") or spec["physics"]["flow"]["time_mode"] == "transient" or "storage" in row:
        terms.append(-_number(row["storage"]))
    if name.startswith("ale-") or "mesh_flux" in row:
        terms.append(_number(row["mesh_flux"]))
    return math.fsum(terms)


def _residuals(name, evidence, spec):
    if name == "interface-heat-balance":
        contacts = {k for k, face in spec["topology"]["interfaces"].items() if face["kind"] == "thermal-contact"}
        if evidence.keys() != contacts:
            raise ValueError("incomplete_contacts")
        return {role: math.fsum(_terms(pair, {"a", "b"})) for role, pair in evidence.items()}
    if name == "interphase-mass-transfer":
        pairs = {(p["primary"], p["secondary"]) for p in spec["physics"]["multiphase"]["interactions"]
                 if p["kind"] in ("lee", "cavitation")}
        if evidence.keys() != {f"{a}:{b}" for a, b in pairs}:
            raise ValueError("missing_transfer")
        return {f"{a}:{b}": math.fsum(_terms(evidence[f"{a}:{b}"], {a, b})) for a, b in pairs}
    if name in ("species-mass", "element-balance"):
        chemistry = spec["physics"]["species"]
        expected = (set(chemistry.get("components", [])) if name == "species-mass" else
                    {atom for row in chemistry.get("element_mass_fractions", {}).values() for atom in row})
        if name == "species-mass" and any(src["species"] not in evidence for src in spec["sources"].values()
                                          if src["kind"] == "species"):
            raise ValueError("missing_source_constituent")
        if expected and evidence.keys() != expected:
            raise ValueError("missing_constituent")
        return {k: _balance(name, v, spec, k if name == "species-mass" else None)
                for k, v in evidence.items()}
    if name == "radiative-heat-balance":
        if set(evidence) != {"fluxes", "sources"}:
            raise ValueError("incomplete_radiation")
        return {name: math.fsum(_terms(evidence["fluxes"]) + _terms(evidence["sources"]))}
    return {name: _balance(name, evidence, spec)}


def _reference(name, key, evidence, spec):
    if name == "interface-heat-balance":
        return max(map(abs, _terms(evidence[key])))
    row = evidence[key] if name in ("species-mass", "element-balance") else evidence
    rates = _terms(row["fluxes"])
    if name.startswith("energy"):
        configured = spec["acceptance"].get("energy_reference_w")
        if configured is not None:
            return _number(configured)
        if spec["physics"]["species"]["reactions"] != "off":
            return math.fsum(map(abs, rates)) / 2
        raise ValueError("missing_energy_reference")
    if any(b["kind"] == "pressure-far-field" for b in spec["expanded_boundaries"].values()):
        ref = spec["reference_values"]
        return math.prod(_number(ref[k]) for k in ("density_kg_m3", "velocity_m_s", "area_m2"))
    return math.fsum(v for v in rates if v > 0)


def audit_v4_conservation(compiled_snapshot: dict, observed_balances: dict) -> dict:
    spec = compiled_snapshot["spec"]
    if spec["schema_version"] != 4:
        raise ValueError("expected_case_graph_v4")
    tolerances = spec["acceptance"]["conservation_tolerances"]
    scale = spec["source"].get("integral_scale", 1.)
    checks = {}
    for name in compiled_snapshot["conservation_clauses"]:
        try:
            evidence = observed_balances[name]
            if not isinstance(evidence, dict) or not evidence:
                raise ValueError("missing_balance")
            raw = _residuals(name, evidence, spec)
            residuals = {k: _number(v * _number(scale)) for k, v in raw.items()}
            worst = max(map(abs, residuals.values()))
            checks[name] = dict(residuals=residuals, absolute_error=worst)
            relative = spec["acceptance"].get("relative_tolerances", {})
            if name not in tolerances and name not in relative:
                checks[name].update(verdict=Verdict.UNKNOWN.value, reason="missing_tolerance")
                continue
            passed = True
            if name in tolerances:
                tol = _number(tolerances[name])
                checks[name].update(tolerance=tol)
                passed = worst <= tol
            if name in relative:
                references = {k: _number(_reference(name, k, evidence, spec)) for k in raw}
                if min(references.values()) <= 0:
                    raise ValueError("missing_positive_reference")
                error = max(_number(abs(v) / references[k]) for k, v in raw.items())
                limit = _number(relative[name])
                checks[name].update(relative_error=error, relative_tolerance=limit, references=references)
                passed = passed and error <= limit
            checks[name]["verdict"] = (MECHANICAL_MAX_VERDICT if passed else Verdict.FAIL).value
        except (KeyError, TypeError, ValueError, ArithmeticError):
            checks[name] = dict(verdict=Verdict.UNKNOWN.value, reason="missing_or_invalid_evidence_or_tolerance")
    verdicts = {row["verdict"] for row in checks.values()}
    overall = (Verdict.UNKNOWN if not checks or Verdict.UNKNOWN.value in verdicts else
               Verdict.FAIL if Verdict.FAIL.value in verdicts else MECHANICAL_MAX_VERDICT)
    return dict(overall_verdict=overall.value, checks=checks, mutation_tier=compiled_snapshot["mutation_tier"],
                integral_scale=scale)


def check_face_heat(spans, data, contract, sample):
    """SV_HEAT_FLUX stores signed W per face, not W/m². No volume source is included."""
    import numpy as np
    from .cff_reader import read_cff_face_field_slices

    expected = {zone: row['heat_rate_w'] for zone, row in sample['boundaries'].items() if 'heat_rate_w' in row}
    walls = contract.get('interface_walls') or {}
    for role, binding in contract['interfaces'].items():
        if contract.get('interfaces', {}).get(role, {}).get('kind', 'thermal-contact') != 'thermal-contact':
            continue
        iw = walls.get(role, {})
        expected[iw.get('a', binding['zones'][0])] = sample['interfaces'][role]['a']
        expected[iw.get('b', binding['zones'][1])] = sample['interfaces'][role]['b']
    if not expected:
        return {}
    target_spans = {zone: spans[zone][0] for zone in expected}
    try:
        sliced = read_cff_face_field_slices(data, 'SV_HEAT_FLUX', target_spans)
    except ValueError as exc:
        if 'explicit_ids_required' in str(exc):
            raise ValueError('invalid_face_heat_layout') from exc
        raise
    measured = {}
    for zone, native in expected.items():
        span = target_spans[zone]
        values = sliced[zone]
        if values.ndim != 1:
            raise ValueError('invalid_face_heat_layout')
        if len(values) != span.stop-span.start or not np.isfinite(values).all():
            raise ValueError('incomplete_face_heat:' + zone)
        measured[zone] = float(values.sum()) * contract.get('integral_scale', 1.)
        if not math.isclose(measured[zone], native, rel_tol=1e-6, abs_tol=1e-9):
            raise ValueError(f'face_heat_mismatch:{zone}:{measured[zone]}:{native}')
    return measured


def interface_side_temperatures(mesh, spans, data, contract, *, depth_m=1.0):
    """Re-derive contact identities from the final mesh before using receipt wall names."""
    from .cff_reader import read_cff_face_field_merged
    from .connectivity import zone_table
    from .contact import Contact, resolve_contacts

    bindings = contract['interfaces']
    contact_roles = {
        role for role, contact in contract['interfaces'].items()
        if contact.get('kind', 'thermal-contact') == 'thermal-contact'
    }
    if not contact_roles:
        return {}
    walls = contract.get('interface_walls')
    if walls is None:
        walls = {role: {'a': bindings[role]['zones'][0], 'b': bindings[role]['zones'][1]} for role in contact_roles
                 if bindings[role]['conformal']}
    if not isinstance(walls, dict) or walls.keys() != contact_roles:
        raise ValueError('incomplete_contact_walls')
    cells = zone_table(mesh, 'cells', ('id',))
    faces = zone_table(mesh, 'faces', ('id', 'zoneType', 'c0', 'c1', 'shadowZoneId'))
    contacts = []
    for role in sorted(contact_roles):
        contact = contract['interfaces'][role]
        binding = bindings[role]
        a, b = (cells[contract['regions'][region]['zone']]['id'] for region in contact['regions'])
        contacts.append(Contact(role, binding['zones'][0], binding['zones'][1], a, b, 'conformal' if binding['conformal'] else 'nonconformal'))
    field = read_cff_face_field_merged(data, 'SV_T')
    if not field['has_explicit_ids'] or field['values'].ndim != 1:
        raise ValueError('invalid_interface_temperature_layout')
    _, readings = resolve_contacts(
        mesh, faces, spans, contacts, depth_m, expected=walls, temperatures=field['values'],
        allow_extra_nci=(contract.get('mesh_interfaces_mode') == 'prepaired-nci'),
    )
    return readings


def solid_heat_metrics(spec, sample):
    """Compute external energy closure and independent interface mismatches in watts."""
    topology = spec["topology"]
    if (set(sample["regions"]) != topology["regions"].keys()
            or set(sample["interfaces"]) != topology["interfaces"].keys()
            or set(sample["boundaries"]) != {b["zone"] for b in spec["expanded_boundaries"].values()}):
        raise ValueError("incomplete_thermal_coverage")
    heat = [_number(row["heat_rate_w"]) for row in sample["boundaries"].values()]
    for source in spec["sources"].values():
        volume = _number(sample["regions"][source["region"]]["volume_m3"])
        if volume <= 0 or source["kind"] != "energy":
            raise ValueError("invalid_thermal_source")
        heat.append(volume * _number(source["value"]))
    ref = _number(spec["acceptance"]["energy_reference_w"])
    if ref <= 0:
        raise ValueError("invalid_energy_reference")
    imbalance = max((abs(_number(side["a"]) + _number(side["b"])) for side in
                     sample["interfaces"].values()), default=0.)
    return {"energy_balance_rel_err": abs(math.fsum(heat)) / ref,
            "interface-heat-balance_balance_rel_err": imbalance / ref}


def verify_solid_heat(spec, receipt, folder):
    import h5py
    from .cff_pair import validate_pair
    from .connectivity import zone_ranges
    from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict

    sample = receipt["fluxes"]
    topology = spec["topology"]
    case, data = folder / "final.cas.h5", folder / "final.dat.h5"
    pair = validate_pair(case, data, spec)
    if pair != receipt["pair"]:
        raise ValueError("thermal_pair_mismatch")
    with h5py.File(case, "r") as cas:
        mesh = cas["meshes/1"]
        spans = zone_ranges(mesh)
        check_face_heat(spans, data, topology, sample)
        temps = interface_side_temperatures(mesh, spans, data, topology, depth_m=spec["source"].get("planar_depth_m", 1.))
    metrics = solid_heat_metrics(spec, sample)
    checks = []
    def compare(key, observed, tolerance):
        checks.append(dict(metric=key, observed=observed, tolerance=tolerance,
                           verdict=(MECHANICAL_MAX_VERDICT if abs(observed) <= tolerance else Verdict.FAIL).value))
    for k, v in metrics.items():
        compare(k, v, spec["acceptance"]["relative_tolerances"][k.removesuffix("_balance_rel_err")])
    for role, row in temps.items():
        resistance = topology["interfaces"][role].get("contact_resistance_m2_k_w", 0.)
        predicted = -sample["interfaces"][role]["a"] * resistance / row["area_a_m2"]
        compare(role + ".jump_k", row["jump_a_minus_b_k"] - predicted, max(1.e-6, abs(predicted)*1.e-6))
    observations = receipt["observations"]
    if set(observations) != spec["observations"].keys() or observations != sample["metrics"]:
        raise ValueError("invalid_thermal_observations")
    for name, obs in spec["observations"].items():
        role = obs["target"]["role"]
        field = obs["field"]["name"]
        if field == "temperature" and obs["reduction"] in ("min", "max"):
            expected = pair["regions"][role][obs["reduction"] + "_k"]
        elif field == "heat-transfer-rate" and obs["reduction"] == "integral":
            expected = -sample["interfaces"][role]["a"]
        else:
            raise ValueError("unsupported_thermal_observation:" + name)
        if not math.isclose(expected, _number(observations[name]), rel_tol=1e-8, abs_tol=1e-9):
            raise ValueError("thermal_observation_mismatch:" + name)
    failed = any(item["verdict"] == Verdict.FAIL.value for item in checks)
    return dict(overall_verdict=(Verdict.FAIL if failed else MECHANICAL_MAX_VERDICT).value, matrix=checks,
                observables=observations, regions=sample["regions"])
