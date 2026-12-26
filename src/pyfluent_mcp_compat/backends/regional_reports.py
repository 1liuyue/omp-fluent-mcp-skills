"""Segment-scoped, deduplicated Fluent report definitions for CHT."""
from contextlib import contextmanager
import math

from .steady import _setting


_FIELDS = {'temperature_k': 'temperature', 'pressure_pa': 'pressure', 'speed_m_s': 'velocity-magnitude'}
_SURFACE = {'min': 'surface-facetmin', 'max': 'surface-facetmax', 'area_average': 'surface-areaavg',
            'mass_weighted_average': 'surface-massavg'}
_VOLUME = {'min': 'volume-min', 'max': 'volume-max', 'volume_average': 'volume-average'}


@contextmanager
def regional_reports(session, contract):
    reports = session.settings.solution.report_definitions
    energy = contract.get('energy_enabled', True)
    definitions = {}
    created = []

    def define(group, kind, zone, field=None):
        signature = (group, kind, zone, field)
        if signature in definitions:
            return definitions[signature]
        collection = getattr(reports, group)
        name = f'omp_regional_{len(definitions)}'
        if name in collection.get_object_names():
            raise ValueError('report_name_conflict:' + name)
        node = collection.create(name)
        created.append((collection, name))
        if kind not in node.report_type.allowed_values():
            raise ValueError(f'unsupported_report:{kind}:{node.report_type.allowed_values()}')
        _setting(node.report_type, kind, True, name)
        if field:
            _setting(node.field, field, True, name + '.field')
        attr = {'volume': 'cell_zones', 'surface': 'surface_names', 'flux': 'boundaries'}[group]
        _setting(getattr(node, attr), [zone], True, name + '.zone')
        definitions[signature] = name
        return name

    def metric_key(obs, role):
        field = obs['field']
        if obs['scope'] == 'region':
            return define('volume', _VOLUME[obs['reduction']], contract['region_bindings'][role], _FIELDS[field])
        if obs['scope'] == 'interface':
            iw = (contract.get('interface_walls') or {}).get(role)
            if iw:
                zone = iw['b'] if (obs['field'] != 'heat_rate_w' and obs.get('side') == 'b') else iw['a']
            else:
                side = 'shadow_zone' if obs.get('side') == 'b' else 'zone'
                zone = contract['interface_bindings'][role][side]
        else:
            zone = contract['bindings'][role]['zone']
        if field == 'heat_rate_w':
            return define('flux', 'flux-heattransfer', zone)
        if field == 'mass_flow_kg_s':
            return define('surface', 'surface-massflowrate', zone)
        return define('surface', _SURFACE[obs['reduction']], zone, _FIELDS[field])

    try:
        groups = dict(regions={}, interfaces={}, boundaries={})
        for role, zone in sorted(contract['region_bindings'].items()):
            row = {'volume_m3': define('volume', 'volume-zonevol', zone)}
            if energy:
                for reduction, kind in _VOLUME.items():
                    row[reduction + '_k'] = define('volume', kind, zone, 'temperature')
            groups['regions'][role] = row
        for role, bc in sorted(contract['boundaries'].items()):
            if bc['kind'] == 'symmetry':
                continue
            zone = contract['bindings'][role]['zone']
            row = {'heat_rate_w': define('flux', 'flux-heattransfer', zone)} if energy else {}
            if bc['kind'] != 'wall':
                row['mass_flow_kg_s'] = define('surface', 'surface-massflowrate', zone)
                if energy:
                    row['temperature_k'] = define('surface', 'surface-massavg', zone, 'temperature')
            groups['boundaries'][zone] = row
        continuity_ifaces: dict[str, tuple[str, str | None]] = {}
        for role, binding in sorted(contract['interface_bindings'].items()):
            iface_meta = (contract.get('interfaces') or {}).get(role, {})
            if iface_meta.get('kind') == 'fluid-continuity':
                z = binding['zone']
                m_key = define('surface', 'surface-massflowrate', z)
                h_key = define('surface', 'surface-massavg', z, 'enthalpy') if energy else None
                continuity_ifaces[role] = (m_key, h_key)
                continue
            iw = (contract.get('interface_walls') or {}).get(role)
            za = iw['a'] if iw else binding['zone']
            zb = iw['b'] if iw else binding['shadow_zone']
            groups['interfaces'][role] = {'a': define('flux', 'flux-heattransfer', za),
                                          'b': define('flux', 'flux-heattransfer', zb)}
        targets, integrals = {}, {}
        for name, obs in sorted(contract['metrics'].items()):
            if obs['scope'] == 'region' and obs['reduction'] == 'integral':
                integrals[name] = obs
                continue
            key = metric_key(obs, obs['role'])
            ref = metric_key(obs, obs['reference_role']) if 'reference_role' in obs else None
            # Native reports are positive into the adjacent region. Declared interface duty is a -> b.
            sign = -1 if obs['scope'] == 'interface' and obs['field'] == 'heat_rate_w' else 1
            targets[name] = key, ref, sign
        names = list(definitions.values())
        heat_columns = {name: name + '(without-sources)' for (_, kind, _, _), name in definitions.items()
                        if kind == 'flux-heattransfer'}

        def scalar(raw, name):
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else None
            if raw is None or isinstance(raw, bool):
                raise ValueError('missing_regional_report:' + name)
            value = float(raw)
            if not math.isfinite(value):
                raise ValueError('nan_or_inf')
            return value

        scale = contract.get('integral_scale', 1.)
        extensive = {name for (_, kind, _, _), name in definitions.items()
                     if kind in ('volume-zonevol', 'surface-massflowrate', 'flux-heattransfer')}

        def sample():
            values = {}
            for row in reports.compute(report_defs=names):
                values.update(row)
            for name in names:
                values[name] = scalar(values.get(name), name)
                column = heat_columns.get(name)
                if column is None:
                    continue
                if column in values:
                    values[name] = scalar(values[column], column)
                elif contract['sources']:
                    raise ValueError('missing_without_sources:' + name)
            if scale != 1.:
                for name in extensive:
                    values[name] *= scale
            regions = {role: {k: values[v] for k, v in row.items()} for role, row in groups['regions'].items()}
            result = {'regions': regions}
            for group in ('interfaces', 'boundaries'):
                result[group] = {role: {k: values[v] for k, v in row.items()} for role, row in groups[group].items()}
            continuity_signs = contract.get('continuity_signs') or {}
            for role, (m_key, h_key) in continuity_ifaces.items():
                # Verified on live Fluent 24.2 SP0: interior surface-massflowrate is positive INTO c0 (c1 -> c0).
                # Default +1 assumes c0 == region_a (flow into c0 => positive mass/heat into region_a).
                into_a_sign = int(continuity_signs.get(role, 1))
                m_dot = values[m_key]
                pair = result['interfaces'][role] = {
                    'mass_a_kg_s': into_a_sign * m_dot,
                    'mass_b_kg_s': -into_a_sign * m_dot,
                }
                if h_key is not None:
                    q_adv = into_a_sign * m_dot * values[h_key]
                    pair.update(a=q_adv, b=-q_adv)
            if contract.get('measurement_monitors'):
                from .measurements import evaluate_measurements
                result['measurements'] = evaluate_measurements(session, contract['measurement_monitors'])
            result['metrics'] = {k: sign * (values[key] - values[ref] if ref else values[key])
                                 for k, (key, ref, sign) in targets.items()}
            if integrals:
                from omp_platform.post.regional_balance import region_integrals
                result['metrics'].update(region_integrals(contract, regions))
            return result

        yield sample
    finally:
        for group, name in reversed(created):
            del group[name]
