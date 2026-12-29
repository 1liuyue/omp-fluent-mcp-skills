"""Frozen transient observables shared by live sampling and offline replay."""
from __future__ import annotations

import math

from .transient import TransientStatsWindow, time_reached


def stats_window(policy, dt):
    minimum = policy.get("min_samples", 4)
    return TransientStatsWindow(
        burn_in_time_s=policy.get("burn_in_time_s", 0.0),
        min_window_s=policy.get("min_window_s") or dt * (minimum - 1),
        min_samples=minimum,
        mean_rel_tol=policy.get("mean_rel_tol", 0.01),
        mean_abs_tol=policy.get("mean_abs_tol", 1e-6),
    )


def _finite(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"invalid_transient_measurement:{label}")
    return float(value)


def port_zones(conditions):
    allowed = {"wall", "axis", "symmetry", "velocity-inlet", "mass-flow-inlet", "pressure-inlet", "pressure-outlet"}
    inlets = sorted(z for z, bc in conditions.items() if bc["kind"].endswith("-inlet"))
    outlets = sorted(z for z, bc in conditions.items() if bc["kind"] == "pressure-outlet")
    if not inlets or not outlets or any(bc["kind"] not in allowed for bc in conditions.values()):
        raise ValueError("internal_port_boundaries_required")
    return inlets, outlets


def port_metrics(conditions, fluxes):
    """Collect every port. Opposite flow or imbalance is a physical check, not missing data."""
    inlets, outlets = port_zones(conditions)
    ports = inlets + outlets
    if {z for z, v in fluxes.items() if "mass_flow_kg_s" in v} != set(ports):
        raise ValueError("transient_port_set_mismatch")
    mass = {z: _finite(fluxes[z].get("mass_flow_kg_s"), z) for z in ports}
    pressure = {z: _finite(fluxes[z].get("pressure_pa"), z) for z in ports}
    values = {f"mass_flow_kg_s:{z}": v for z, v in mass.items()}
    for inlet in inlets:
        for outlet in outlets:
            label = f"drop_pa:{inlet}:{outlet}"
            if label in values:
                raise ValueError("ambiguous_transient_port_label")
            values[label] = _finite(pressure[inlet] - pressure[outlet], label)
    entering = math.fsum(mass[z] for z in inlets)
    balance = dict(
        direction_ok=all(mass[z] > 0 for z in inlets) and all(mass[z] < 0 for z in outlets),
        relative_imbalance=abs(math.fsum(mass.values())) / entering if entering > 0 else None,
    )
    return values, balance


def scalar_metrics(fluxes, measurements, *, ports=None, required=None, conditions=None):
    if not isinstance(fluxes, dict) or not all(isinstance(v, dict) for v in fluxes.values()):
        raise ValueError("invalid_transient_fluxes")
    if conditions is not None:
        expected = {z for z, bc in conditions.items() if bc["kind"] not in ("wall", "axis", "symmetry")}
        if {z for z, v in fluxes.items() if "mass_flow_kg_s" in v} != expected:
            raise ValueError("transient_port_set_mismatch")
    if ports is not None:
        out, _ = port_metrics(ports, fluxes)
    else:
        flows = [_finite(v["mass_flow_kg_s"], z) for z, v in fluxes.items()
                 if "mass_flow_kg_s" in v]
        out = {"net_mass_flow_kg_s": math.fsum(flows)} if flows else {}
    if required is not None and set(measurements) != set(required):
        raise ValueError("transient_measurement_set_mismatch")
    for name, value in measurements.items():
        if name in out:
            raise ValueError(f"duplicate_transient_metric:{name}")
        out[name] = _finite(value.get("value") if isinstance(value, dict) else value, name)
    return out


class StatisticsUnverified(ValueError):
    """Keep the legacy error code and the independently recomputed window diagnosis."""

    def __init__(self, stats, recorded):
        super().__init__('transient_statistics_unverified')
        recorded = recorded or {}
        self.observation = dict(stats, recorded_verdict=recorded.get('verdict'),
                                record_mismatch=any(k in recorded and recorded[k] != v for k, v in stats.items()))


def replay_statistics(spec, cfg, stage):
    """Rebuild statistics from native reports rather than trusting cached scalar summaries."""
    from .transient import check_cfl_budget, compute_time_series_stats
    from ..verdicts import MECHANICAL_MAX_VERDICT

    tm = cfg["transient_monitor"]
    dt = cfg["time_step_s"]
    window = stats_window(tm, dt)
    conditions = {spec["bindings"][r]["zone"]: bc for r, bc in spec["boundaries"].items()}
    ports = conditions if tm.get("port_statistics") else None
    if ports is not None:
        mass = _finite(stage["initial_inventory"].get("mass_kg"), "initial_mass_kg")
        if mass <= 0:
            raise ValueError("nonpositive_initial_mass")
    active = []
    balances = []
    for row in stage["batches"]:
        values = scalar_metrics(row["fluxes"], row["measurements"], ports=ports,
                                required=spec.get("measurements") or {}, conditions=conditions)
        if values != row["metrics"] or any(type(v) not in (float, int) for v in row["metrics"].values()):
            raise ValueError("transient_metric_replay_mismatch")
        if ports is not None:
            current = _finite(row["inventory"].get("mass_kg"), "mass_kg")
            if not math.isclose(mass, current, rel_tol=1e-10):
                raise ValueError("fixed_domain_mass_changed")
            _, balance = port_metrics(ports, row["fluxes"])
            if not balance["direction_ok"]:
                raise ValueError("transient_port_direction")
            balances.append(balance["relative_imbalance"])
        t = row["flow_time_s"]
        window.observe(time_s=t, inner_converged=row["all_inner_converged"], metrics=values)
        if time_reached(t, tm.get("burn_in_time_s", 0)):
            active.append(dict(time_s=t, metrics=values))

    stats = window.evaluate()
    complete = MECHANICAL_MAX_VERDICT.value
    if stats["verdict"] != complete or (stage.get("stats_window") or {}).get("verdict") != complete:
        raise StatisticsUnverified(stats, stage.get("stats_window"))
    if tm.get("max_cfl") is not None:
        cfl = check_cfl_budget(dt_s=dt, velocity_m_s=tm["characteristic_velocity_m_s"],
                               min_cell_size_m=tm["min_cell_size_m"], max_cfl=tm["max_cfl"])
        if cfl["verdict"] != complete or cfl != stage.get("cfl_check"):
            raise ValueError("transient_cfl_budget_not_verified")
    if key := tm.get("fft_measurement"):
        signal = compute_time_series_stats(active, key)
        saved = stage.get("spectral_stats") or {}
        freq = signal["dominant_freq_hz"]
        if (not freq or saved.get("key") != key or not math.isclose(
                _finite(saved.get("dominant_freq_hz"), "frequency"), freq, rel_tol=1e-9)):
            raise ValueError("transient_spectrum_unverified")
    result = dict(window=stats)
    if balances:
        result["port_balance"] = dict(samples=len(balances), max_relative_imbalance=max(balances),
                                      within_limit=max(balances) <= spec["tolerances"]["mass_balance_rel_tol"])
    return result
