"""Steady, incompressible smooth-pipe pressure-gradient comparison."""
import math

import numpy as np

from ..tx.case_spec_ir import is_finite_number


def friction_fit(positions_m, pressures_pa, *, diameter_m, area_m2, density_kg_m3, viscosity_pa_s, mass_flow_kg_s):
    """Use a measured bulk velocity, nominal diameter and least-squares static pressure slope."""
    if len(positions_m) < 3 or positions_m.keys() != pressures_pa.keys():
        raise ValueError('missing_or_unexpected_pressure_section')
    values = [diameter_m, area_m2, density_kg_m3, viscosity_pa_s, mass_flow_kg_s]
    if (not all(is_finite_number(v) and v > 0 for v in values)
            or not all(is_finite_number(v) for v in [*positions_m.values(), *pressures_pa.values()])):
        raise ValueError('invalid_flow_or_pressure_sample')
    keys = sorted(positions_m, key=positions_m.get)
    x = np.array([positions_m[k] for k in keys], dtype=float)
    p = np.array([pressures_pa[k] for k in keys], dtype=float)
    if np.any(np.diff(x) <= 0) or np.any(np.diff(p) >= 0):
        raise ValueError('expected_distinct_stations_with_decreasing_pressure')
    x -= x.mean()
    p -= p.mean()
    slope = float((x @ p)/(x @ x))
    diff = p - slope*x
    r2 = float(1 - (diff @ diff)/(p @ p))
    u = mass_flow_kg_s/(density_kg_m3*area_m2)
    re = density_kg_m3*u*diameter_m/viscosity_pa_s
    factor = -2*diameter_m*slope/(density_kg_m3*u*u)
    if not all(math.isfinite(v) for v in (slope, r2, factor, u, re)) or factor <= 0 or re <= 0:
        raise ValueError('invalid_pressure_fit')
    return dict(slope_pa_m=slope, r_squared=r2, bulk_m_s=u, re_D=re, darcy_f=factor)


def compare_friction(fit, reference, *, relative_tol, reynolds_tol, min_r_squared):
    """Report engineering agreement separately from the experimental uncertainty."""
    if (not all(is_finite_number(v) and 0 < v < 1 for v in (relative_tol, reynolds_tol, min_r_squared))
            or not all(is_finite_number(row[k]) and row[k] > 0 for k in ('darcy_f','re_D')
                       for row in (fit, reference))
            or not is_finite_number(fit['r_squared']) or not 0 <= fit['r_squared'] <= 1
            or not is_finite_number(reference['reported_experimental_error_pct'])
            or reference['reported_experimental_error_pct'] < 0):
        raise ValueError('invalid_friction_comparison')
    delta = abs(fit['darcy_f']/reference['darcy_f']-1)
    mismatch = abs(fit['re_D']/reference['re_D']-1)
    eligible = mismatch <= reynolds_tol and fit['r_squared'] > min_r_squared
    return dict(eligible=eligible, relative_error=delta, reynolds_relative_error=mismatch,
                within_tolerance=eligible and delta <= relative_tol,
                within_reported_error=eligible and 100*delta <= reference['reported_experimental_error_pct'])

def smooth_pipe_baseline(reynolds):
    """Prandtl's implicit Darcy relation, an empirical control independent of the solver."""
    if not is_finite_number(reynolds) or not 1.e4 <= reynolds <= 1.e7:
        raise ValueError("unsupported_baseline_reynolds")
    # Solve z = 2 log10(Re / z) - 0.8, z = 1 / sqrt(f).
    low, high = 1., 20.
    for _ in range(64):
        z = (low + high)/2
        if z + .8 > 2*math.log10(reynolds/z):
            high = z
        else:
            low = z
    return 1/z**2
