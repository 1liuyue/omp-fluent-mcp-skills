"""Offline Tier 1 balance checks over a common [start, end] window in seconds.

Each active clause needs {"window": [t0, t1], "data": ...}. Report integrated
control-volume storage *rates*, outward boundary fluxes, and sources positive
into the volume. Transfer rows are signed into each recipient. Particle mass
and impulse are totals over the window. All quantities are SI. Evidence is
already integrated by the caller, never inferred from a steady-state assumption.

Tolerances are keyed by clause kind except for dpm_momentum (N s) and
surface_exchange (element rates), which differ in units from their parent.
Q_ref is the largest absolute term of each independent scalar equation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from omp_platform.physics.frontier_plugins import ConservationClause, FrontierPlan
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


@dataclass(frozen=True)
class Tolerance:
    eps_abs: float
    eps_rel: float
    q_floor: float

    def limit(self, reference):
        values = [_number(v) for v in (self.eps_abs, self.eps_rel, self.q_floor)]
        if min(values) < 0:
            raise ValueError("negative tolerance")
        return _number(self.eps_abs + self.eps_rel * max(reference, self.q_floor))


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid scalar")
    return value


def _row(data, keys):
    if not isinstance(data, dict) or data.keys() != set(keys):
        raise ValueError("incomplete or unexpected terms")
    return data


def _terms(data, *names):
    _row(data, names)
    return tuple(_number(data[name]) for name in names)


def _window(row):
    window = _row(row, ("window", "data"))["window"]
    if not isinstance(window, list) or len(window) != 2 or _number(window[0]) >= _number(window[1]):
        raise ValueError("invalid window")
    return window


class _Missing(ValueError):
    pass


def _transfers(clause, evidence):
    """One mapping per declared pair, in declaration order."""
    _window(evidence["interphase_transfer"])
    rows = evidence["interphase_transfer"]["data"]
    if not isinstance(rows, list) or not clause.pairs:
        raise ValueError("missing pairs")
    for pair, row in zip(clause.pairs, rows, strict=True):
        yield pair, _terms(row, *pair)


def _phase_residuals(clause, evidence):
    if clause.kind == "interphase_transfer":
        for index, (_, terms) in enumerate(_transfers(clause, evidence)):
            yield str(index), terms, "INTERPHASE_MASS_IMBALANCE", clause.kind
        return

    data = _row(evidence[clause.kind]["data"], clause.members)
    sources = {phase: [] for phase in clause.members}
    if clause.pairs:
        for pair, rates in _transfers(clause, evidence):
            for phase, rate in zip(pair, rates):
                sources[phase].append(-rate)
    for phase in clause.members:
        storage, flux, source = _terms(data[phase], "storage_rate", "net_outflow", "source")
        yield phase, (storage, flux, -source, *sources[phase]), "PHASE_MASS_IMBALANCE", clause.kind


def _missing_sources(clause, row):
    data = row.get("data") if isinstance(row, dict) else None
    if not isinstance(data, dict):
        data = {}
    if clause.kind == "ale_storage" and data.get("storage_rate") is None:
        yield "ALE_STORAGE_MISSING"
    if clause.two_way:
        if not all(isinstance(data.get(k), list) and len(data[k]) == 3
                   for k in ("particle_impulse", "continuous_impulse")):
            yield "DPM_MOMENTUM_AUDIT_MISSING"
    if (clause.two_way or clause.evaporating) and data.get("continuous_mass_exchange") is None:
        yield "DPM_MASS_AUDIT_MISSING"


def _particles(clause, data):
    required = {"injected", "escaped", "trapped", "storage_change", "particle_mass_exchange"}
    if clause.two_way:
        required.update(("particle_impulse", "continuous_impulse"))
    if clause.two_way or clause.evaporating:
        required.add("continuous_mass_exchange")
    _row(data, required)
    # Positive particle exchange adds mass to the particles (negative for evaporation).
    exchange = _number(data["particle_mass_exchange"])
    mass = (_number(data["storage_change"]), _number(data["escaped"]),
            _number(data["trapped"]), -_number(data["injected"]), -exchange)
    yield "particle_mass", mass, "DPM_PARTICLE_MASS_IMBALANCE", clause.kind
    if clause.two_way or clause.evaporating:
        mass_pair = (exchange, _number(data["continuous_mass_exchange"]))
        yield "mass_exchange", mass_pair, "DPM_MASS_IMBALANCE", clause.kind
    if clause.two_way:
        for axis, particle, continuous in zip("xyz", data["particle_impulse"], data["continuous_impulse"]):
            yield axis, (_number(particle), _number(continuous)), "DPM_MOMENTUM_IMBALANCE", "dpm_momentum"


def _chemistry(clause, data):
    if clause.kind == "element_balance":
        for element, row in _row(data, clause.members).items():
            inlet, outlet, storage, wall, source = _terms(
                row, "inlet", "outlet", "storage_rate", "wall_deposition", "source")
            yield element, (outlet, -inlet, storage, wall, -source), "ELEMENT_IMBALANCE", clause.kind
    else:
        _row(data, ("coverages", "exchange"))
        fractions = _terms(data["coverages"], *clause.sites)
        yield "coverage", (*fractions, -1), "SURFACE_SITE_IMBALANCE", clause.kind
        for element, row in _row(data["exchange"], clause.members).items():
            yield f"exchange:{element}", _terms(row, "gas", "solid"), "SURFACE_ELEMENT_IMBALANCE", "surface_exchange"


def _equations(clause: ConservationClause, evidence):
    kind = clause.kind
    data = evidence[kind]["data"]
    if kind in ("phase_mass", "interphase_transfer"):
        yield from _phase_residuals(clause, evidence)
    elif kind == "dpm_exchange":
        yield from _particles(clause, data)
    elif kind in ("element_balance", "surface_site_balance"):
        yield from _chemistry(clause, data)
    elif kind == "ale_storage":
        storage, flux, source = _terms(data, "storage_rate", "ale_net_outflow", "source")
        yield kind, (storage, flux, -source), "ALE_STORAGE_IMBALANCE", kind
    elif kind == "geometric_conservation":
        rate, swept = _terms(data, "volume_rate", "swept_volume_flux")
        yield kind, (rate, -swept), "GEOMETRIC_IMBALANCE", kind
    else:
        raise _Missing("UNSUPPORTED_CLAUSE")


def _check(clause, evidence, tolerances):
    residuals, limits, reasons = {}, {}, []
    for key, terms, code, group in _equations(clause, evidence):
        residuals[key] = _number(math.fsum(terms))
        tolerance = tolerances[group]
        if not isinstance(tolerance, Tolerance):
            raise ValueError("invalid tolerance")
        limits[key] = tolerance.limit(max(map(abs, terms)))
        if abs(residuals[key]) > limits[key]:
            reasons.append(code)
    if not residuals:
        raise _Missing("MISSING_EQUATIONS")
    if clause.kind == "surface_site_balance":
        fractions = evidence[clause.kind]["data"]["coverages"]
        if any(not 0 <= v <= 1 for v in fractions.values()):
            reasons.append("SURFACE_COVERAGE_RANGE")
    return dict(verdict=Verdict.FAIL if reasons else MECHANICAL_MAX_VERDICT,
                residuals=residuals, limits=limits, reasons=sorted(set(reasons)))


def audit_frontier_conservation(compiled_plan: FrontierPlan, evidence: dict,
                                tolerances: dict[str, Tolerance]) -> dict:
    """Audit only compiled obligations. No active obligation means not applicable."""
    checks = {}
    windows = {}
    for clause in compiled_plan.conservation_clauses:
        kind = clause.kind
        row = evidence.get(kind) if isinstance(evidence, dict) else None
        missing = list(_missing_sources(clause, row))
        if missing:
            checks[kind] = dict(verdict=Verdict.UNKNOWN, reasons=missing)
            continue
        try:
            windows[kind] = _window(row)
            checks[kind] = _check(clause, evidence, tolerances)
        except _Missing as exc:
            checks[kind] = dict(verdict=Verdict.UNKNOWN, reasons=[str(exc)])
        except (KeyError, TypeError, ValueError, ArithmeticError):
            checks[kind] = dict(verdict=Verdict.UNKNOWN, reasons=["MISSING_OR_INVALID_EVIDENCE_OR_TOLERANCE"])
    if len({tuple(w) for w in windows.values()}) > 1:
        for kind in windows:
            checks[kind] = dict(verdict=Verdict.UNKNOWN, reasons=["TIME_WINDOW_MISMATCH"])
    verdicts = {check["verdict"] for check in checks.values()}
    overall = (Verdict.NOT_APPLICABLE if not checks else
               Verdict.UNKNOWN if Verdict.UNKNOWN in verdicts else
               Verdict.FAIL if Verdict.FAIL in verdicts else MECHANICAL_MAX_VERDICT)
    return dict(overall_verdict=overall, checks=checks)
