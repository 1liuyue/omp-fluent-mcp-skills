"""Signed balances for steady thermal regions. Native fluxes are inward positive."""
from __future__ import annotations

import math

from ..convergence.window import StabilityWindow
from ..tx.case_spec_ir import is_finite_number
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict


def number(value, key):
    if not is_finite_number(value):
        raise ValueError('invalid_regional_measurement:' + key)
    return value


def source_power(contract, regions):
    terms = {r: [] for r in contract['regions']}
    for src in contract['sources'].values():
        role = src['region']
        volume = number(regions[role]['volume_m3'], role)
        if volume <= 0:
            raise ValueError('invalid_region_volume:' + role)
        terms[role].append(number(src['power_density_w_m3'] * volume, role))
    return {r: math.fsum(values) for r, values in terms.items()}


def region_integrals(contract, regions, powers=None):
    result = {}
    for key, obs in contract['metrics'].items():
        if obs['scope'] != 'region' or obs['reduction'] != 'integral':
            continue
        role = obs['role']
        row = regions[role]
        if obs['field'] == 'volume_m3':
            value = row['volume_m3']
        elif obs['field'] == 'temperature_integral_k_m3':
            value = row['volume_average_k'] * row['volume_m3']
        elif obs['field'] == 'source_power_w':
            if powers is None:
                powers = source_power(contract, regions)
            value = powers[role]
        else:
            raise ValueError('unsupported_region_integral:' + key)
        result[key] = number(value, key)
    return result


def check_face_heat(spans, data, contract, sample):
    """SV_HEAT_FLUX stores signed W per face, not W/m². No volume source is included."""
    import numpy as np
    from .cff_reader import read_cff_face_field_slices

    expected = {zone: row['heat_rate_w'] for zone, row in sample['boundaries'].items() if 'heat_rate_w' in row}
    walls = contract.get('interface_walls') or {}
    for role, binding in contract['interface_bindings'].items():
        if contract.get('interfaces', {}).get(role, {}).get('kind', 'thermal-contact') != 'thermal-contact':
            continue
        iw = walls.get(role, {})
        expected[iw.get('a', binding['zone'])] = sample['interfaces'][role]['a']
        expected[iw.get('b', binding['shadow_zone'])] = sample['interfaces'][role]['b']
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

    bindings = contract['interface_bindings']
    contact_roles = {
        role for role, contact in contract['interfaces'].items()
        if contact.get('kind', 'thermal-contact') == 'thermal-contact'
    }
    if not contact_roles:
        return {}
    walls = contract.get('interface_walls')
    if walls is None:
        # Older conformal receipts use the original frozen names.
        walls = {role: {'a': bindings[role]['zone'], 'b': bindings[role]['shadow_zone']} for role in contact_roles
                 if bindings[role]['connection'] == 'conformal'}
    if not isinstance(walls, dict) or walls.keys() != contact_roles:
        raise ValueError('incomplete_contact_walls')
    cells = zone_table(mesh, 'cells', ('id',))
    faces = zone_table(mesh, 'faces', ('id', 'zoneType', 'c0', 'c1', 'shadowZoneId'))
    contacts = []
    for role in sorted(contact_roles):
        contact = contract['interfaces'][role]
        binding = bindings[role]
        a, b = (cells[contract['region_bindings'][contact[k]]]['id'] for k in ('region_a', 'region_b'))
        contacts.append(Contact(role, binding['zone'], binding['shadow_zone'], a, b, binding['connection']))
    field = read_cff_face_field_merged(data, 'SV_T')
    if not field['has_explicit_ids'] or field['values'].ndim != 1:
        raise ValueError('invalid_interface_temperature_layout')
    _, readings = resolve_contacts(
        mesh, faces, spans, contacts, depth_m, expected=walls, temperatures=field['values'],
        allow_extra_nci=(contract.get('mesh_interfaces_mode') == 'prepaired-nci'),
    )
    return readings


def _eval_property(prop, temp_k: float) -> float:
    """Evaluate a constant or piecewise-linear SI material property at temp_k (no extrapolation)."""
    if isinstance(prop, (int, float)) and not isinstance(prop, bool):
        val = float(prop)
        if not math.isfinite(val) or val <= 0:
            raise ValueError('invalid_material_property')
        return val
    if isinstance(prop, dict) and prop.get('model') == 'piecewise-linear':
        rows = prop.get('data')
        if not isinstance(rows, list) or len(rows) < 2:
            raise ValueError('invalid_piecewise_linear_property')
        parsed: list[tuple[float, float]] = []
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) != 2:
                raise ValueError('invalid_piecewise_linear_property')
            tk, vk = row
            if (isinstance(tk, bool) or isinstance(vk, bool)
                    or not isinstance(tk, (int, float)) or not isinstance(vk, (int, float))
                    or not math.isfinite(float(tk)) or not math.isfinite(float(vk))
                    or float(tk) <= 0 or float(vk) <= 0):
                raise ValueError('invalid_piecewise_linear_property')
            if parsed and float(tk) <= parsed[-1][0]:
                raise ValueError('non_increasing_temperature_knots')
            parsed.append((float(tk), float(vk)))
        t = float(temp_k)
        if not math.isfinite(t) or t < parsed[0][0] - 1e-9 or t > parsed[-1][0] + 1e-9:
            raise ValueError(f'temperature_out_of_property_range:{t}')
        for (t0, v0), (t1, v1) in zip(parsed, parsed[1:]):
            if t0 - 1e-9 <= t <= t1 + 1e-9:
                frac = min(1.0, max(0.0, (t - t0) / (t1 - t0)))
                return v0 + frac * (v1 - v0)
    raise ValueError('unsupported_property_law')


def audit_interior_continuity_flux(
    *,
    mass_flux_a_to_b_kg_s,
    temp_a_k,
    temp_b_k,
    area_m2,
    center_distance_m,
    specific_heat_j_kg_k,
    thermal_conductivity_w_m_k,
    reference_temp_k: float = 298.15,
    integral_scale: float = 1.0,
) -> dict[str, float | int | None]:
    """Compute independent advective and diffusive heat + mass transport across a conformal fluid-continuity interface.

    Sign convention:
    - ``mass_flux_a_to_b_kg_s`` > 0 means mass leaves region A into region B.
    - ``into_a_w`` / ``into_b_w`` follow the regional balance convention (heat entering region is positive).
    - Upwind face temperature is used for advection; two-point gradient is used for Fourier diffusion.
    """
    import numpy as np

    mdot = np.asarray(mass_flux_a_to_b_kg_s, dtype=np.float64).reshape(-1)
    ta = np.asarray(temp_a_k, dtype=np.float64).reshape(-1)
    tb = np.asarray(temp_b_k, dtype=np.float64).reshape(-1)
    area = np.asarray(area_m2, dtype=np.float64).reshape(-1)
    dist = np.asarray(center_distance_m, dtype=np.float64).reshape(-1)
    n = mdot.size
    if n == 0 or any(arr.size != n for arr in (ta, tb, area, dist)):
        raise ValueError('interior_flux_shape_mismatch')
    if not all(np.isfinite(arr).all() for arr in (mdot, ta, tb, area, dist)):
        raise ValueError('interior_flux_non_finite')
    if (ta <= 0).any() or (tb <= 0).any() or (area <= 0).any() or (dist <= 0).any():
        raise ValueError('interior_flux_non_positive_geometry_or_temp')
    scale = number(integral_scale, 'integral_scale')
    t_ref = number(reference_temp_k, 'reference_temp_k')
    if scale <= 0 or t_ref <= 0:
        raise ValueError('invalid_interior_flux_reference')

    adv_terms: list[float] = []
    diff_terms: list[float] = []
    for i in range(n):
        m_i = float(mdot[i])
        ta_i, tb_i = float(ta[i]), float(tb[i])
        t_upwind = ta_i if m_i >= 0.0 else tb_i
        t_face = 0.5 * (ta_i + tb_i)
        cp_i = _eval_property(specific_heat_j_kg_k, t_upwind)
        k_i = _eval_property(thermal_conductivity_w_m_k, t_face)
        # Positive q_adv / q_diff represent energy flowing from region A into region B
        adv_terms.append(m_i * cp_i * (t_upwind - t_ref))
        diff_terms.append(-k_i * (tb_i - ta_i) / float(dist[i]) * float(area[i]))

    mass_a_to_b = float(math.fsum(float(x) for x in mdot)) * scale
    q_adv_a_to_b = float(math.fsum(adv_terms)) * scale
    q_diff_a_to_b = float(math.fsum(diff_terms)) * scale
    q_total_a_to_b = q_adv_a_to_b + q_diff_a_to_b
    peclet = abs(q_adv_a_to_b) / abs(q_diff_a_to_b) if abs(q_diff_a_to_b) > 0.0 else None
    return {
        'mass_flow_a_to_b_kg_s': mass_a_to_b,
        'mass_into_a_kg_s': -mass_a_to_b,
        'mass_into_b_kg_s': mass_a_to_b,
        'advective_heat_a_to_b_w': q_adv_a_to_b,
        'diffusive_heat_a_to_b_w': q_diff_a_to_b,
        'total_heat_a_to_b_w': q_total_a_to_b,
        'into_a_w': -q_total_a_to_b,
        'into_b_w': q_total_a_to_b,
        'peclet_ratio': peclet,
        'face_count': n,
    }


def thermal_balance(contract, sample, *, contact_temperatures=None, energy_enabled=True):
    """Online budgets, plus the independent contact law when final CFF fields are available."""
    limits = contract['tolerances']
    vof = contract.get('vof')
    regions = contract['regions']
    if (sample['regions'].keys() != regions.keys() or sample['interfaces'].keys() != contract['interfaces'].keys()
            or sample['metrics'].keys() != contract['metrics'].keys()):
        raise ValueError('regional_measurement_coverage')
    matrix = []
    metrics = {}
    heat = {r: [] for r in regions}
    mass = {r: [] for r, region in regions.items() if region['kind'] == 'fluid'}
    external = []
    sources = source_power(contract, sample['regions']) if energy_enabled else {}
    ports = {}
    interface_rates = {}

    def check(key, observed, tolerance, basis):
        number(observed, key)
        metrics[key] = observed
        verdict = MECHANICAL_MAX_VERDICT if observed <= tolerance else Verdict.FAIL
        matrix.append(dict(metric=key, observed=observed, tolerance=tolerance, basis=basis, verdict=verdict.value))

    def energy(key, signed):
        if 'energy_balance_abs_tol_w' in limits:
            check(key + ':abs_w', abs(signed), limits['energy_balance_abs_tol_w'], 'W')
        if 'energy_balance_rel_tol' in limits:
            check(key + ':relative', abs(signed)/limits['energy_reference_w'], limits['energy_balance_rel_tol'],
                  'frozen_reference_w')

    def mass_check(key, rates):
        if vof:
            check(key + ':abs_kg_s', abs(math.fsum(rates)), vof['vent_mass_abs_tol_kg_s'], 'absolute_mass_flux')
            return
        incoming = math.fsum(x for x in rates if x > 0)
        if incoming <= 0:
            return  # Closed loops have no inlet reference; face-flux closure is checked from CFF.
        check(key, abs(math.fsum(rates))/incoming, limits['mass_balance_rel_tol'], 'incoming_mass')

    for role, row in sample['regions'].items():
        volume = number(row['volume_m3'], role)
        if volume <= 0:
            raise ValueError('invalid_region_state:' + role)
        if energy_enabled:
            low, mean, high = (number(row[key], role) for key in ('min_k', 'volume_average_k', 'max_k'))
            tol = max(1e-8, 1e-11 * max(abs(low), abs(high)))
            if low <= 0 or low > high or mean < low - tol or mean > high + tol:
                raise ValueError('invalid_region_state:' + role)
            heat[role].append(sources[role])
    expected = {contract['bindings'][r]['zone'] for r, bc in contract['boundaries'].items() if bc['kind'] != 'symmetry'}
    if sample['boundaries'].keys() != expected:
        raise ValueError('regional_boundary_coverage')
    for role, bc in contract['boundaries'].items():
        if bc['kind'] == 'symmetry':
            continue
        zone = contract['bindings'][role]['zone']
        row = sample['boundaries'][zone]
        if energy_enabled:
            q = number(row['heat_rate_w'], zone)
            heat[bc['region']].append(q)
            external.append(q)
        if bc['kind'] != 'wall':
            rate = number(row['mass_flow_kg_s'], zone)
            if not (vof and role == vof['vent']) and not (rate > 0 if bc['kind'].endswith('inlet') else rate < 0):
                raise ValueError('invalid_or_reversed_flux:' + zone)
            mass[bc['region']].append(rate)
            ports[zone] = rate
    if energy_enabled and contact_temperatures is not None:
        from ..tx.regional_spec import CONTACT_LIMITS
        contact_roles = {r for r, c in contract['interfaces'].items() if c.get('kind', 'thermal-contact') == 'thermal-contact'}
        if contact_temperatures.keys() != contact_roles:
            raise ValueError('incomplete_contact_temperatures')
        # Old snapshots predate this criterion. Report the policy without changing their hashes.
        frozen = CONTACT_LIMITS.keys() <= limits.keys()
        law = limits if frozen else {**CONTACT_LIMITS, **limits}
    for role, contact in contract['interfaces'].items():
        pair = sample['interfaces'][role]
        interface_rates[role] = {}
        if energy_enabled:
            qa, qb = (number(pair[side], role) for side in ('a', 'b'))
            heat[contact['region_a']].append(qa)
            heat[contact['region_b']].append(qb)
            interface_rates[role].update(into_a_w=qa, into_b_w=qb, imbalance_w=qa + qb)
            energy('interface:' + role, qa + qb)
        if contact.get('kind') == 'fluid-continuity':
            if 'mass_a_kg_s' not in pair or 'mass_b_kg_s' not in pair:
                raise ValueError('missing_interior_mass_flux:' + role)
            ma, mb = number(pair['mass_a_kg_s'], role), number(pair['mass_b_kg_s'], role)
            mass[contact['region_a']].append(ma)
            mass[contact['region_b']].append(mb)
            interface_rates[role].update(mass_into_a_kg_s=ma, mass_into_b_kg_s=mb, mass_imbalance_kg_s=ma + mb)
            if vof:
                mass_check('interface:' + role, (ma, mb))
            elif 'mass_balance_rel_tol' in limits:
                denom = max(abs(ma), abs(mb))
                if denom > 0:
                    check('interface:' + role + ':mass', abs(ma + mb) / denom, limits['mass_balance_rel_tol'], 'interface_mass')
        if energy_enabled and contact_temperatures is not None and contact.get('kind') == 'thermal-contact':
            observed = contact_temperatures[role]
            area = number(observed['area_a_m2'], role)
            resistance = number(contact['contact_resistance_m2_k_w'], role)
            if area <= 0 or resistance < 0:
                raise ValueError('invalid_contact_law:' + role)
            predicted = number(-qa * resistance / area, role)
            error = abs(observed['jump_a_minus_b_k'] - predicted)
            tolerance = max(law['contact_jump_abs_tol_k'], law['contact_jump_rel_tol'] * abs(predicted))
            check('interface:' + role + ':jump_error_k', error, number(tolerance, role), 'K')
            interface_rates[role].update(predicted_jump_k=predicted, jump_error_k=error,
                                         jump_limit_source='frozen' if frozen else 'legacy_default')
    prepaired_nci = contract.get('mesh_interfaces_mode') == 'prepaired-nci'
    if not prepaired_nci:
        for role, rates in mass.items():
            mass_check('mass:' + role, rates)
    if vof:
        from ..tx.vof import phase_balance
        inventory = sample.get('phase_inventory') or {}
        if not isinstance(inventory, dict) or inventory.get('phase') != vof['patch']['phase']:
            raise ValueError('missing_or_wrong_vof_phase_inventory')
        initial, current = inventory.get('initial_volume_m3'), inventory.get('current_volume_m3')
        vent = contract['bindings'][vof['vent']]['zone']
        for key, (value, limit) in phase_balance(vof, ports[vent], initial, current).items():
            check(key, value, limit, 'absolute_vent_flow' if key.startswith('vent_') else 'patched_phase_volume')
        volumes = [number(row.get('volume_m3'), role) for role, row in sample['regions'].items()]
        if min(volumes) <= 0 or max(initial, current) >= math.fsum(volumes):
            raise ValueError('vof_phase_fills_domain')
    elif mass:
        mass_check('mass_balance_rel_err', ports.values())
    residuals = {r: math.fsum(rates) for r, rates in heat.items()} if energy_enabled else {}
    if energy_enabled:
        if not prepaired_nci:
            for role, net in residuals.items():
                energy('region:' + role, net)
        # Internal surfaces never enter the external balance, even if the two sides disagree.
        total = math.fsum(external + list(sources.values()))
        energy('global', total)
    else:
        total = None
    for key, value in sample['metrics'].items():
        number(value, key)
    observed = sample['metrics']
    for name, integral in region_integrals(contract, sample['regions'], sources if energy_enabled else None).items():
        if not math.isclose(observed[name], integral, rel_tol=1e-9, abs_tol=1e-12):
            raise ValueError('region_integral_mismatch:' + name)
    if 'engineering' in contract:
        from ..tx.engineering import evaluate
        derived, checks = evaluate(contract['metrics'], contract['engineering'], observed)
        observed = {**observed, **derived}
        for key, (error, tolerance, unit) in checks.items():
            check('engineering:' + key, error, tolerance, unit)
    monitors = contract.get('measurement_monitors', {})
    reports = sample.get('measurements', {})
    if reports.keys() != monitors.keys():
        raise ValueError('regional_report_coverage')
    if monitors:
        observed = {**observed, **{name: number(reports[name], name) for name in monitors}}
    return dict(overall_verdict=(MECHANICAL_MAX_VERDICT if all(x['observed'] <= x['tolerance'] for x in matrix)
                                 else Verdict.FAIL).value, matrix=matrix, metrics=metrics,
                basis=('phase_inventory_and_vent_mass' if vof else
                       'heat_into_region_positive' if energy_enabled else 'isothermal_mass_balance'),
                source_power_w=sources, regional_net_w=residuals, global_net_w=total, interfaces=interface_rates,
                regions=sample['regions'], observables=observed, boundaries=sample['boundaries'])


class RegionalConvergence:
    def __init__(self, policy, contract):
        self.policy = policy
        self.contract = contract
        self.ports = [contract['bindings'][role]['zone'] for role, bc in contract['boundaries'].items()
                      if bc['kind'] not in ('wall', 'symmetry')]
        monitored = {'mass_flow:' + z: (policy['absolute_tol_kg_s'], policy['relative_tol']) for z in self.ports}
        monitored.update({'target:' + name: (obs['absolute_tol'], obs['relative_tol'])
                          for name, obs in contract['metrics'].items()})
        monitored.update({'target:' + name: (obs['absolute_tol'], obs['relative_tol'])
                          for name, obs in contract.get('engineering', {}).get('derived', {}).items()})
        monitored.update({'target:' + name: (obs['absolute_tol'], obs['relative_tol'])
                          for name, obs in contract.get('measurement_monitors', {}).items()})
        self.window = StabilityWindow(policy, monitored)

    def sample(self, residuals, fluxes, age_s, *, iteration):
        if not is_finite_number(age_s) or not 0 <= age_s <= self.policy['max_sample_age_s']:
            raise ValueError('missing_or_stale_residuals')
        audit = thermal_balance(self.contract, fluxes, energy_enabled=self.contract.get('energy_enabled', True))
        balances = {x['metric']: (x['observed'], x['tolerance']) for x in audit['matrix']}
        values = {'mass_flow:' + z: fluxes['boundaries'][z]['mass_flow_kg_s'] for z in self.ports}
        values.update({'target:' + k: v for k, v in audit['observables'].items()})
        result = self.window.observe(iteration, residuals, balances, values)
        return dict(result, metrics=audit['metrics'], observables=audit['observables'])
