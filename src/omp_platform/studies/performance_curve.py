"""Frozen operating points and SI total-to-static curves for regional MRF studies."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from collections import defaultdict

from ..tx.ir_types import is_finite_number
from ..tx.spec_fields import _Strict


class PerformanceCurve(_Strict):
    rotor: str
    volume_flow: str
    inlet_total_pressure: str
    outlet_static_pressure: str
    torque: str

    def operating_point(self, spec):
        if spec.get('execution') != 'regional_solve' or spec['source']['dimension'] != 3:
            raise ValueError('performance_curve requires a 3D regional_solve')
        mrf = spec['regions'].get(self.rotor, {}).get('mrf')
        if not mrf:
            raise ValueError('performance_curve requires an MRF fluid region')
        reports = spec.get('measurements', {})
        conditions = {spec['bindings'][role]['zone']: bc for role, bc in spec['boundaries'].items()}

        def report(name, kind):
            entry = reports.get(name, {})
            if (entry.get('kind') != kind or entry.get('per_zone') or entry.get('reference_role')
                    or not entry.get('absolute_tol') or 'relative_tol' not in entry):
                raise ValueError('performance_curve requires a monitored scalar report: ' + name)
            return entry

        def surface(name, field, reduction, port):
            entry = report(name, 'surface')
            if entry['field'] != field or entry['reduction'] != reduction or len(entry['zones']) != 1:
                raise ValueError(f'{name} must be {field}/{reduction} on one port')
            zone, = entry['zones']
            if not conditions.get(zone, {}).get('kind', '').endswith(port):
                raise ValueError('incorrect performance curve port: ' + name)
            return zone

        inlet = surface(self.volume_flow, 'volume_flow_m3_s', 'integral', '-inlet')
        if inlet != surface(self.inlet_total_pressure, 'total_pressure_pa', 'area_average', '-inlet'):
            raise ValueError('volume flow and total pressure must use the same inlet')
        outlet = surface(self.outlet_static_pressure, 'pressure_pa', 'area_average', 'pressure-outlet')
        moment = report(self.torque, 'force')
        if (moment.get('quantity') != 'moment' or moment.get('scaled') is not False
                or not moment['zones'] or any(conditions[z]['kind'] != 'wall'
                    or conditions[z]['region'] != self.rotor for z in moment['zones'])):
            raise ValueError('performance_curve requires dimensional moment on rotor walls')
        for vector, target in [('moment_axis', 'axis'), ('moment_center_m', 'origin_m')]:
            if not all(math.isclose(a, b, abs_tol=1e-12, rel_tol=1e-10)
                       for a, b in zip(moment[vector], mrf[target], strict=True)):
                raise ValueError('moment and MRF mismatch: ' + vector)
        return dict(omega_rad_s=mrf['omega_rad_s'], outlet_pressure_pa=conditions[outlet]['gauge_pressure_pa'],
                    outlet_zone=outlet)

    def sample(self, measurements):
        if any(not is_finite_number(measurements.get(name)) for name in (
                self.volume_flow, self.inlet_total_pressure, self.outlet_static_pressure, self.torque)):
            raise ValueError('missing_or_invalid_curve_measurement')
        pt, ps = measurements[self.inlet_total_pressure], measurements[self.outlet_static_pressure]
        if not math.isfinite(ps - pt):
            raise ValueError('nonfinite_pressure_rise')
        return dict(volume_flow_m3_s=measurements[self.volume_flow], inlet_total_pressure_pa=pt,
                    outlet_static_pressure_pa=ps, pressure_rise_pa=ps - pt, torque_n_m=measurements[self.torque])


def curve_binding(plan, baseline_digest, prepared):
    """Check all frozen targets before the first project is created."""
    curve = plan.performance_curve
    backpressure = [p for p in plan.parameters.values() if p.group == 'boundaries' and p.field == 'gauge_pressure']
    speeds = [p for p in plan.parameters.values() if p.group == 'mrf' and p.role == curve.rotor]
    if (len(backpressure) != 1 or len(speeds) > 1 or len(plan.parameters) != 1 + len(speeds)
            or plan.gci_metric or any(p.mesh_derivation is not None for p in plan.points)):
        raise ValueError('performance_curve sweeps one outlet gauge_pressure and optionally rotor omega_rad_s')
    expected = {}
    by_speed = defaultdict(set)
    for point, spec in prepared:
        operating = curve.operating_point(spec)
        if spec['bindings'][backpressure[0].role]['zone'] != operating['outlet_zone']:
            raise ValueError('swept outlet differs from static pressure report')
        pressures = by_speed[operating['omega_rad_s']]
        if operating['outlet_pressure_pa'] in pressures:
            raise ValueError('duplicate performance_curve operating point')
        pressures.add(operating['outlet_pressure_pa'])
        expected[point.name] = dict(operating=operating, values=point.values)
    if any(len(pressures) < 2 for pressures in by_speed.values()):
        raise ValueError('performance_curve needs at least two outlet pressures per speed')
    canonical = json.dumps(plan.model_dump(), sort_keys=True, allow_nan=False).encode()
    return dict(plan_sha256=hashlib.sha256(canonical).hexdigest(), baseline_sha256=baseline_digest,
                reports=curve.model_dump(), expected=expected)


def curve_point(binding, study, spec, evidence):
    curve = PerformanceCurve.model_validate(binding['reports'])
    operating = curve.operating_point(spec)
    if binding['expected'].get(study['name']) != dict(operating=operating, values=study['values']):
        raise ValueError('performance_curve frozen operating point mismatch')
    if evidence['verdict'] != 'EVIDENCE-COMPLETE':
        return None, evidence.get('reason') or evidence['verdict']
    try:
        values = curve.sample(evidence.get('measurements', {}))
    except ValueError as exc:
        return None, str(exc)
    return dict(name=study['name'], **operating, **values), None


def summarize_curve(binding, rows):
    by_speed = defaultdict(list)
    names = {row['name'] for row in rows}
    if len(names) != len(rows):
        raise ValueError('duplicate performance_curve run')
    missing = sorted(binding['expected'].keys() - names)
    rejected = {}
    for row in rows:
        if row.get('curve_point') is None:
            rejected[row['name']] = row['curve_reason']
            continue
        point = row['curve_point']
        by_speed[point['omega_rad_s']].append(point)
    series = [dict(omega_rad_s=speed, points=sorted(points, key=lambda p: (p['volume_flow_m3_s'], p['name'])))
              for speed, points in sorted(by_speed.items())]
    return dict(complete=not (missing or rejected), missing=missing, rejected=rejected, series=series,
                plan_sha256=binding['plan_sha256'], baseline_sha256=binding['baseline_sha256'],
                basis='outlet_static_area_average_minus_inlet_total_area_average')


def curve_csv(curve):
    if not curve or not curve['complete']:
        raise ValueError('CSV requires a complete verified performance_curve')
    out = io.StringIO()
    fields = ['name', 'omega_rad_s', 'outlet_pressure_pa', 'volume_flow_m3_s', 'inlet_total_pressure_pa',
              'outlet_static_pressure_pa', 'pressure_rise_pa', 'torque_n_m']
    writer = csv.DictWriter(out, fieldnames=fields, lineterminator='\n')
    writer.writeheader()
    for series in curve['series']:
        for point in series['points']:
            writer.writerow({name: point[name] for name in fields})
    return out.getvalue()
