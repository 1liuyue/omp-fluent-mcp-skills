"""Live transient observations and guarded dual-time RPCs, not batch or checkpoint policy."""
from __future__ import annotations

import math
from typing import Any

from omp_platform.tx.transient import TransientIO

from .measurements import evaluate_measurements
from .shared_physics import energy_options
from ..fluent242.adapter import iteration_transcript
from .monitored import dual_time_batch, surface_reports


def _read_flow_time(session: Any) -> float:
    """Require live solver time independently of the transcript and requested dt."""
    if not hasattr(session, "rp_vars"):
        raise ValueError("missing_transient_flow_time")
    raw = session.rp_vars("flow-time")
    if type(raw) not in (int, float) or not math.isfinite(raw):
        raise ValueError("missing_transient_flow_time")
    return float(raw)


def _inventory(session, settings, *, cross_check=False):
    """Obtain independent SI inventories on the fixed fluid domain."""
    zones = settings.get("regions")
    if not zones:
        return {"unavailable": "missing_fluid_zones"}
    # PyFluent validates string locations against the top-level cell-zone
    # groups. Pass the actual fluid children so a zone name cannot be
    # mistaken for a group or a boundary with the same name.
    try:
        fluid = session.settings.setup.cell_zone_conditions.fluid
        locations = [fluid[zone] for zone in zones]
    except Exception as exc:
        return {"unavailable": "fluid_zone_lookup:" + type(exc).__name__}
    values = {}
    fields = {"mass_kg": "Density"}
    if settings["physics"]["energy"]:
        # rho*E = rho*H_total - p_abs, for a stationary control volume.
        fields["energy_j"] = "Density * SpecificTotalEnthalpy - AbsolutePressure"
        if cross_check:
            fields.update(enthalpy_j="Density * SpecificTotalEnthalpy", pressure_volume_j="AbsolutePressure")
    if cross_check:
        fields["volume_m3"] = "1"
    for field, expression in fields.items():
        try:
            raw = session.fields.reduction.volume_integral(expression=expression, locations=locations)
        except Exception as exc:
            # Some hosts do not expose every reduction or field. Preserve UNKNOWN.
            values[field + "_unavailable"] = type(exc).__name__
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise ValueError(f"invalid_inventory:{field}")
        if field in ("mass_kg", "volume_m3") and raw <= 0:
            raise ValueError(f"nonpositive_inventory:{field}")
        values[field] = float(raw)
    return values


def transient_io(session, settings, methods, control) -> TransientIO:
    def iterate(transcript, dt, count, maximum):
        with iteration_transcript(session, transcript, guard=control):
            observed = dual_time_batch(session.settings.solution.run_calculation, dt, count, maximum, control)
        if session.application_runtime.is_solution_data_available() is not True:
            raise ValueError('Solver produced no transient solution data')
        return observed

    def verify(phase, final):
        from .shared_setup import configure_flow
        control()
        actual = configure_flow(session, settings, write=False, guard=control)
        if actual != methods["settings"]:
            raise ValueError("transient_settings_drift:" + phase)

    return TransientIO(
        flow_time=lambda: _read_flow_time(session),
        inventory=lambda: _inventory(session, settings),
        iterate=iterate,
        reports=lambda: surface_reports(session, settings, guard=control),
        measurements=lambda: evaluate_measurements(session, settings['measurements']),
        energy_options=lambda: energy_options(session.settings.setup.models, guard=None),
        verify=verify,
    )
