"""Frozen boundary objectives: direct face values, global IDs, SI; no cell proxies."""
import json

import h5py
import numpy as np

from .cff_reader import read_cff_face_field_merged
from .connectivity import face_topology, zone_ranges
from .facts import RunFacts
from ..tx.segments import checked_checkpoint

UNITS = {'pressure_drop':'Pa', 'uniformity':'1', 'temperature':'K', 'mass_flow':'kg/s'}


def summarize(values, weights, *, mixing=False):
    x, w = np.asarray(values, float), np.asarray(weights, float)
    if (x.shape != w.shape or x.ndim != 1 or not np.isfinite(x).all() or not np.isfinite(w).all()
            or np.any(w < 0) or not 0 < w.sum() < np.inf):
        raise ValueError('invalid samples or zero weight')
    mean = float(np.average(x, weights=w))
    if not np.isfinite(mean):
        raise ValueError('nonfinite weighted mean')
    if not mixing:
        return mean
    if x.min() < -1e-8 or x.max() > 1+1e-8 or mean <= 1e-15:
        raise ValueError('undefined uniformity')
    return 1 - float(np.average(np.abs(x-mean), weights=w))/(2*mean)


def _areas(polygons):
    if polygons[0].shape[1] == 2:
        areas = [np.linalg.norm(p[1]-p[0]) for p in polygons]  # frozen unit depth
    else:
        areas = [np.linalg.norm(np.cross(p[1:-1]-p[0], p[2:]-p[0]).sum(axis=0))/2 for p in polygons]
    weights = np.asarray(areas)
    if not np.isfinite(weights).all() or (weights<=0).any():
        raise ValueError('invalid boundary face area')
    return weights


def objective_window(history, point):
    """Use distinct terminal observations from this uninterrupted control regime only."""
    size = point['iteration_window']
    names = point['objectives']
    samples = []
    previous = None
    for row in reversed(history):
        if row['decision']=='recover':
            break
        values = row.get('objective_values')
        # Sparse periodic snapshots cannot replace consecutive terminal batches.
        if values is None and 'batch_elapsed_s' in row:
            break
        if values is not None:
            step = row['last']['iter']
            if previous is not None and step >= previous:
                raise ValueError('non-increasing objective samples')
            if values.keys()!=names.keys() or not all(np.isfinite(x) for x in values.values()):
                raise ValueError('invalid objective samples')
            previous = step
            samples.append(values)
        if row.get('window_reset') or len(samples)==size:
            break
    ranges = {}
    if len(samples)==size:
        for name in names:
            series = [sample[name] for sample in samples]
            ranges[name] = max(series)-min(series)
    return dict(count=len(samples), ranges=ranges, ready=bool(ranges) and all(
        value<=names[name]['iteration_abs_tol'] for name,value in ranges.items()))


def gate_checkpoint(root, label, spec, history):
    from ..studies.study import Objective
    point = spec['study_point']
    row = history[-1]
    directory = root/'solve/checkpoints'
    objectives = {k:Objective.model_validate(v) for k,v in point['objectives'].items()}
    ports = Ports(directory/(label+'.cas.h5'),spec,objectives)
    data = directory/(label+'.dat.h5')
    row['objective_values'] = ports.measure(data)
    row['native_check'] = verify_native(spec, row['fluxes'], row['objective_values'], ports, data)
    window = row['objective_window'] = objective_window(history,point)
    if row['decision']=='converged' and not window['ready']:
        row['decision'] = 'continue'
        row['reasons'] = ['study_objective_window'] + ([] if row.get('remaining') else ['iteration_limit'])


def native_values(spec, fluxes):
    """Never equate a mass average with an area average or uniformity index."""
    def stream(role):
        return fluxes[spec['expanded_boundaries'][role]['zone']]
    native = {}
    for name, obj in spec['study_point']['objectives'].items():
        metric = obj['metric']
        if obj['weighting'] != 'mass' or metric == 'uniformity':
            continue
        sample = stream(obj['role'])
        if metric=='pressure_drop':
            value = sample['pressure_pa']-stream(obj['reference'])['pressure_pa']
        else:
            value = sample['mass_flow_kg_s' if metric=='mass_flow' else 'temperature_k']
        if not np.isfinite(value):
            raise ValueError('nonfinite_native_objective:'+name)
        native[name] = value
    return native


def native_window(history, spec):
    """A veto only. Even a stable online window cannot certify convergence."""
    point = spec['study_point']
    n = point['iteration_window']
    samples = []
    for row in reversed(history[-n:]):
        if row['decision']=='recover':
            break
        samples.append(native_values(spec, row['fluxes']))
        if row.get('window_reset'):
            break
    ranges = {}
    if len(samples)==n:
        for name in samples[0]:
            series = [s[name] for s in samples]
            ranges[name] = max(series)-min(series)
    return dict(count=len(samples), ranges=ranges,
                unstable=any(v>point['objectives'][k]['iteration_abs_tol'] for k,v in ranges.items()))


def verify_native(spec, fluxes, measured, ports, data):
    from .sections import port_flux_check
    checks = port_flux_check(ports.case, data, fluxes)
    if not checks or not all(c['matches'] for c in checks.values()):
        raise ValueError('checkpoint_mass_flux_mismatch')
    native = native_values(spec, fluxes)
    for name,value in native.items():
        if not np.isclose(value, measured[name], rtol=1e-6, atol=1e-12):
            raise ValueError('checkpoint_native_mismatch:'+name)
    return dict(ports=checks, objectives=native, cff_only=sorted(measured.keys()-native.keys()))


class Ports:
    def __init__(self, case, spec, objectives):
        self.spec, self.objectives = spec, objectives
        self.case = case
        roles = {role for obj in objectives.values() for role in (obj.role, obj.reference) if role}
        surface_geometry = any(o.weighting=='area' or o.metric=='uniformity' for o in objectives.values())
        with h5py.File(case) as f:
            mesh = f['meshes/1']
            if surface_geometry:
                points, faces, zones, _, _ = face_topology(mesh)
            else:
                zones = zone_ranges(mesh)
        self.geometry = {}
        self.node_ids = {}
        for role in roles:
            span, interior = zones[spec['expanded_boundaries'][role]['zone']]
            if interior:
                raise ValueError('boundary expected')
            polygons = [points[face] for face in faces[span]] if surface_geometry else None
            if surface_geometry:
                self.node_ids[role] = faces[span]
            self.geometry[role] = span, polygons, _areas(polygons) if surface_geometry else None

    def measure(self, data, *, panels=None):
        fields = {}

        def read(role, field):
            if field not in fields:
                record = read_cff_face_field_merged(data, field)
                if not record['has_explicit_ids']:
                    raise ValueError('face IDs required')
                fields[field] = record['values']
            span = self.geometry[role][0]
            values = fields[field][span]
            if len(values) != span.stop-span.start or not np.isfinite(values).all():
                raise ValueError('missing face coverage: '+role+':'+field)
            return values

        def mean(role, field, objective, name):
            _, polygons, area = self.geometry[role]
            weights = area if objective.weighting=='area' else np.abs(read(role,'SV_FLUX'))
            values = read(role,field)
            if field=='SV_Y':
                order = self.spec['physics']['species']['components']
                if values.shape != (len(area),len(order)) or np.any(abs(values.sum(1)-1)>1e-6):
                    raise ValueError('invalid species layout or closure')
                values = values[:,order.index(objective.species)]
                if panels is not None:
                    panels[name] = (polygons, values.copy(), self.node_ids[role])
            return summarize(values, weights, mixing=field=='SV_Y')

        result = {}
        for name, obj in self.objectives.items():
            if obj.metric=='mass_flow':
                value = -float(read(obj.role,'SV_FLUX').sum())
            elif obj.metric=='pressure_drop':
                value = mean(obj.role,'SV_P',obj,name)-mean(obj.reference,'SV_P',obj,name)
            else:
                value = mean(obj.role,'SV_Y' if obj.metric=='uniformity' else 'SV_T',obj,name)
            if not np.isfinite(value):
                raise ValueError('nonfinite objective')
            result[name] = value
        return result


def engineering_values(design, spec, observed, evidence):
    """Derive only named SI quantities from the same measured, qualified study point."""
    from .solve_evidence import _port_integral_scale

    def evaluate(rule):
        def require(ok, reason):
            if not ok:
                raise ValueError(reason)

        def zone(role):
            return spec["expanded_boundaries"][role]["zone"]

        def net(role, inward):
            sample = evidence["ports"][zone(role)]
            require(sample["matches"] and sample["outgoing_kg_s" if inward else "incoming_kg_s"] == 0,
                    "unverified_port_or_backflow")
            rate = sample["net_kg_s"] * (1 if inward else -1)
            require(np.isfinite(rate) and rate > 0, "no_forward_flow")
            return rate

        names = rule.objectives
        inputs = [design.objectives[name] for name in names]
        values = [observed[name]["value"] for name in names]
        for name, obj, value in zip(names, inputs, values):
            require(observed[name]["unit"] == UNITS[obj.metric] and np.isfinite(value), "invalid_objective")
        source = spec["source"]
        if source["dimension"] == 2:
            require(source.get("two_dim_space") == "planar" and source.get("reference_depth_m") == 1.
                    and _port_integral_scale(spec) == 1., "unit_depth_required")
        meta = dict(inputs=dict(zip(names, values)), basis="unit_depth_m" if source["dimension"] == 2 else "3d")
        if rule.metric == "flow_fraction":
            rates = [net(o.role, False) for o in inputs]
            require(np.allclose(rates, -np.array(values), rtol=1e-6, atol=1e-12), "flow_mismatch")
            meta.update(outlet_kg_s=rates)
            value, unit = rates[0] / sum(rates), "1"
        elif rule.metric == "hydraulic_power":
            dp, flow = values
            require(np.isclose(net(inputs[0].role, True), flow, rtol=1e-6, atol=1e-12), "flow_mismatch")
            net(inputs[0].reference, False)
            fluids = [m for m in spec["materials"].values() if m["kind"] in ("fluid", "mixture")]
            require(len(fluids) == 1, "unique_fluid_required")
            density = fluids[0]["properties"]["density_kg_m3"]
            rho = density["value"]
            require(density["kind"] == "constant" and type(rho) in (float, int)
                    and np.isfinite(rho) and rho > 0, "verified_constant_density_required")
            meta.update(density_kg_m3=rho, volume_flow_m3_s=flow/rho,
                        pressure="static", weighting=inputs[0].weighting)
            value, unit = dp * (flow/rho), "W"
        else:
            boundary = spec["expanded_boundaries"][rule.heat_role]
            require(boundary["kind"] == "wall", "heated_wall_required")
            power = evidence["thermal"][boundary["zone"]]["heat_rate_w"]
            require(np.isfinite(power) and power > 0, "positive_heat_input_required")
            meta.update(heat_role=rule.heat_role, heat_rate_w=power)
            value, unit = (values[0] - values[1]) / power, "K/W"
        require(np.isfinite(value), "nonfinite_derived_metric")
        return dict(state="measured", value=value, unit=unit, **meta)

    results = {}
    for key, rule in design.engineering.items():
        try:
            results[key] = evaluate(rule)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            results[key] = dict(state="unavailable", reason=str(exc))
    return results


def measure_window(store, spec, design, receipt, panels):
    root = store.run_dir/'solve/final'
    ports = Ports(root/'final.cas.h5',spec,design.objectives)
    values = ports.measure(root/'final.dat.h5', panels=panels)
    last = receipt['stages'][-1]
    end = last['last']['iter']
    history = {end: values}
    reason = None
    if 'iteration_window' in spec.get('study_point',{}):
        samples = {row['last']['iter']: row['objective_values'] for row in last['batches'] if 'objective_values' in row}
    else:
        samples = None
    for tx in reversed(store.list_transactions()):
        if len(history) >= design.iteration_window:
            break
        if tx['layer']!='solve' or tx['status']!='committed' or ':part:' not in tx['idempotency_key']:
            continue
        record = json.loads(tx['readback_json'])
        step = record.get('last_iteration')
        if record.get('stage')!=len(receipt['stages'])-1 or not record.get('batches') or step in history:
            continue
        if (step is None or step >= min(history) or step <= last['initial_iteration']
                or any(row.get('window_reset') or row['decision']=='recover' for row in last['batches']
                       if row['last']['iter']>step)):
            break
        try:
            ref = (store.measurement_checkpoint(record) if isinstance(store, RunFacts)
                   else checked_checkpoint(store.run_dir, record))
            stem = ref.removeprefix('pyfluent-ckpt-')
            directory = store.run_dir/'solve/checkpoints'
            # A partition may number faces differently from the final export.
            earlier = Ports(directory/(stem+'.cas.h5'),spec,design.objectives)
            history[step] = earlier.measure(directory/(stem+'.dat.h5'))
        except (OSError, ValueError, KeyError) as exc:
            reason = str(exc)
            break
    if samples is not None:
        for step, observed in history.items():
            if step not in samples or any(not np.isclose(samples[step][k],v,rtol=1e-10,atol=1e-14) for k,v in observed.items()):
                raise ValueError('checkpoint_objectives_changed')
    objectives = {}
    for name, obj in design.objectives.items():
        series = [row[name] for row in history.values()]
        spread = max(series)-min(series) if len(series)==design.iteration_window else None
        validation = None
        if obj.measurement is not None:
            validation = dict(measured=obj.measurement, measurement_uncertainty=obj.measurement_uncertainty,
                              difference=values[name]-obj.measurement)
        tol = spec.get('study_point',{}).get('objectives',{}).get(name,{}).get('iteration_abs_tol',obj.iteration_abs_tol)
        objectives[name] = dict(value=values[name], unit=UNITS[obj.metric], iteration_range=spread, iteration_abs_tol=tol,
                                iteration_ok=spread is not None and spread<=tol,
                                measurement=validation, model_uncertainty=None)
    return dict(objectives=objectives, history=[dict(iteration=i, values=history[i]) for i in sorted(history)],
                window_reason=reason or ('insufficient_checkpoints' if len(history)<design.iteration_window else None))
