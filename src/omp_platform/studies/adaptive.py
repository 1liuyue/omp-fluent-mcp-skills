"""Choose only pre-authorized scales. Reconstruct every choice from committed meshes."""
import json
import math

from ..meshing.binding import selected_mesh
from ..security import resolve_confined_path
from ..store import RunStore
from .study import checked


def choose(scales, measured, ratio):
    """Fit local h ~ scale**p. Predictions order probes; only measured h admits a mesh."""
    pending = dict(scales)
    selected, probes, valid = [], {}, []
    for _ in scales:
        if len(selected) == 3 or not pending:
            break
        predicted = None
        if selected:
            last = selected[-1]
            pending = {k:s for k,s in pending.items() if s < scales[last]}
            if not pending:
                break
            exponent = 1.
            if len(valid) >= 2:
                a,b = valid[-2:]
                slope = math.log(measured[a]['h_m']/measured[b]['h_m']) / math.log(scales[a]/scales[b])
                if slope > 0:
                    exponent = max(.25, min(2., slope))
            predicted = scales[last] / ratio**(1/exponent)
            # Prefer a scale on the finer side, leaving room for another level.
            candidates = [k for k,s in pending.items() if s <= predicted]
            name = max(candidates, key=pending.get) if candidates else min(pending, key=pending.get)
            if len(selected)==1 and name==min(pending,key=pending.get) and len(pending)>1:
                name = sorted(pending, key=pending.get)[1]
        else:
            name = max(pending, key=pending.get)
        pending.pop(name)
        if name not in measured:
            return dict(state='probe', next=name, predicted_scale=predicted, selected=selected, probes=probes)
        obs = measured[name]
        probe = probes[name] = dict(obs, predicted_scale=predicted)
        if obs.get('failed'):
            probe['decision'] = 'rejected_mesh'
            continue
        h = obs['h_m']
        if not math.isfinite(h) or h <= 0:
            raise ValueError('invalid effective spacing')
        valid.append(name)
        if selected:
            probe['ratio'] = measured[selected[-1]]['h_m']/h
            if probe['ratio'] < ratio:
                probe['decision'] = 'insufficient_effective_refinement'
                continue
        selected.append(name)
        probe['decision'] = 'selected'
    return dict(state='ready' if len(selected)==3 else 'candidate_budget_exhausted', selected=selected, probes=probes)


def selection(control, definition):
    points = definition['points']
    scales = {k:p['scale'] for k,p in points.items()}
    observed = {}
    while True:
        decision = choose(scales, observed, definition['plan']['min_ratio'])
        if decision['state'] != 'probe':
            return decision
        name = decision['next']
        point = points[name]
        runs = control.run_dir.parent
        child = RunStore(resolve_confined_path(runs/point['run_id'], [runs], must_exist=True))
        spec = checked(child)
        if spec.get('study_point') != point or child.has_unresolved_transactions():
            raise ValueError('mesh_candidate_unresolved_or_changed:'+name)
        txs = [t for t in child.list_transactions() if t['layer']=='mesh']
        if not txs:
            return decision
        if len(txs)!=1:
            raise ValueError('mesh_candidate_already_attempted:'+name)
        tx = txs[0]
        if tx['status']=='rolled_back':
            reason = json.loads(tx['error_json'])['detail']
            # Admission refusal happens before starting a mesher. No mesh exists to revalidate.
            if reason!='insufficient_available_memory' and not reason.startswith(('quality_gate_failed:', 'first_layer_not_verified:')):
                raise ValueError('mesh_probe_stopped:'+name+':'+reason)
            observed[name] = dict(failed=True, reason=reason, tx_id=tx['tx_id'])
            continue
        _, source = selected_mesh(child,spec)
        mesh = json.loads(tx['readback_json'])
        volume = mesh['quality']['volume_m3']
        count = source['cell_count']
        if not 0 < count <= spec['mesh']['max_cells'] or not 0 < volume < math.inf:
            raise ValueError('invalid mesh size or volume')
        observed[name] = dict(h_m=(volume/count)**(1/source['dimension']), cells=count, volume_m3=volume,
                              mesh_sha256=source['sha256'], tx_id=tx['tx_id'])


def require_candidate(control, definition, point, layer):
    if not definition['plan'].get('adaptive_mesh'):
        return
    state = selection(control, definition)
    allowed = ([state['next']] if layer=='mesh' and state['state']=='probe' else
               state['selected'] if layer=='solve' and state['state']=='ready' else [])
    if not any(definition['points'][name]==point for name in allowed):
        raise ValueError('adaptive_mesh_not_admitted')
