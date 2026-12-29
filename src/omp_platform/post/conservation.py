"""Offline v4 balances. All rates are signed inward except storage (accumulation).

Evidence is keyed by clause. Each row has fluxes (role -> rate), optional
sources (source name -> integrated rate), storage and mesh_flux (ALE correction).
Rates are for the reference depth. Tolerances are absolute in physical SI units.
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


def _balance(name, row, spec):
    energy = name.startswith(("energy", "ale-energy"))
    family = "energy" if energy else "mass"
    if name in ("species-mass", "element-balance"):
        family = "species"
    excluded = {"symmetry", "axis", "fan", "porous-jump"}
    if not energy:
        excluded.add("wall")
    ports = {k for k, bc in spec["expanded_boundaries"].items() if bc["kind"] not in excluded}
    sources = {k for k, src in spec["sources"].items() if src["kind"] == family}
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
        return {k: _balance(name, v, spec) for k, v in evidence.items()}
    if name == "radiative-heat-balance":
        if set(evidence) != {"fluxes", "sources"}:
            raise ValueError("incomplete_radiation")
        return {name: math.fsum(_terms(evidence["fluxes"]) + _terms(evidence["sources"]))}
    return {name: _balance(name, evidence, spec)}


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
            if name not in tolerances:
                checks[name].update(verdict=Verdict.UNKNOWN.value, reason="missing_tolerance")
                continue
            tol = _number(tolerances[name])
            checks[name].update(tolerance=tol, verdict=(MECHANICAL_MAX_VERDICT if worst <= tol else Verdict.FAIL).value)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            checks[name] = dict(verdict=Verdict.UNKNOWN.value, reason="missing_or_invalid_evidence_or_tolerance")
    verdicts = {row["verdict"] for row in checks.values()}
    overall = (Verdict.UNKNOWN if not checks or Verdict.UNKNOWN.value in verdicts else
               Verdict.FAIL if Verdict.FAIL.value in verdicts else MECHANICAL_MAX_VERDICT)
    return dict(overall_verdict=overall.value, checks=checks, mutation_tier=compiled_snapshot["mutation_tier"],
                integral_scale=scale)
