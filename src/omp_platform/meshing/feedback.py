"""Read-only, provenance-bound first-layer guidance; never promotes or modifies a mesh."""
import math

import h5py
from ..physics import audit_yplus, operating_scales
from ..post.cff_reader import read_cff_face_field_merged
from ..post.connectivity import zone_ranges
from ..post.solve_evidence import verified_solution
from ..verdicts import MECHANICAL_MAX_VERDICT


def layer_advice(values, *, target, first_height_m=None, min_factor=.5):
    if not math.isfinite(target) or target <= 0 or not 0 < min_factor < 1:
        raise ValueError('positive target and minimum scale in (0,1) required')
    if first_height_m is not None and (not math.isfinite(first_height_m) or first_height_m <= 0):
        raise ValueError('first height must be finite and positive')
    check = audit_yplus(values, wall_treatment='low_re')
    if not check['summary'] or check['non_finite_count'] or check['summary']['p95'] <= 0:
        return dict(status='blocked', reason='missing_or_invalid_wall_data', audit=check)
    factor = max(min_factor, min(1., target/check['summary']['p95']))
    result = dict(status='refine' if factor < 1 else 'hold', audit=check, height_factor=factor,
                  target_p95=target, meets_low_re=check['verdict']==MECHANICAL_MAX_VERDICT.value)
    if first_height_m is not None:
        result['proposed_height_m'] = first_height_m * factor
    return result


def design_boundary_layer(*, length_m, density_kg_m3, viscosity_pa_s, velocity_m_s, target_yplus,
                          gap_m, growth, outer_height_m, max_layers):
    scales = operating_scales(velocity_m_s,length_m,density_kg_m3,viscosity_pa_s,target_yplus=target_yplus)
    if (not 1 < growth <= 2 or type(max_layers)!=int or not 1<=max_layers<=100 or
            not all(math.isfinite(x) and x>0 for x in (gap_m,outer_height_m))):
        raise ValueError('positive clearance, core size, bounded layers and growth required')
    first = scales['first_layer_height_m']
    count = max(1,1+math.ceil(math.log(outer_height_m/first,growth)))
    layers = min(max_layers,count)
    total = first*math.expm1(layers*math.log(growth))/(growth-1)
    return dict(status='blocked' if 2*total>=gap_m else 'advisory', first_height_m=first,
                growth=growth,layers=layers,total_thickness_m=total,outer_target_reached=count<=layers,
                assumption='turbulent_flat_plate_cell_center',scales=scales)


def predict_mesh_resources(samples, signature, cells):
    """Empirical envelope for matching host, topology, equations, precision and parallelism."""
    if type(cells)!=int or cells<=0 or not all(k in signature for k in
            ('profile_sha256','topology','equations','species','precision','cores')):
        raise ValueError('positive cell count and complete workload signature required')
    rows = [r for r in samples if r['signature']==signature]
    if not rows:
        return dict(status='unknown',reason='no_matching_measurements')
    ranges = {}
    for key in ('peak_sampled_rss_bytes','disk_bytes','elapsed_s'):
        rates=[]
        for row in rows:
            if any(not math.isfinite(v) or v<=0 for v in (row[key],row['cell_count'])):
                raise ValueError('invalid resource observation')
            rates.append(row[key]/row['cell_count'])
        ranges[key]=[cells*min(rates),cells*max(rates)]
    return dict(status='advisory',sample_count=len(rows),cell_count=cells,observed_rate_envelope=ranges,
                uncertainty='single_sample_no_spread_estimate' if len(rows)==1 else 'empirical_not_a_bound')


def _wall_decision(walls, count, remaining_attempts, max_cells, first_height):
    """One prism control spans every wall. Budget limits apply only to a change."""
    if not walls or any(w['status'] == 'blocked' for w in walls.values()):
        return dict(status='blocked', decision='blocked', reason='missing_or_invalid_wall_data', requires_new_run=False)
    factor = min(w['height_factor'] for w in walls.values())
    change = factor < 1.
    result = dict(status='advisory', decision='refine' if change else 'hold', height_factor=factor,
                  requires_new_run=change, remaining_attempts=remaining_attempts, max_cells=max_cells)
    if first_height is not None:
        result.update(first_height_m=first_height, proposed_height_m=first_height * factor)
    if change:
        if remaining_attempts is not None and remaining_attempts <= 0:
            result.update(status='blocked', reason='no_remaining_remesh_budget')
        elif max_cells is not None and count >= max_cells:
            result.update(status='blocked', reason='cell_limit_reached')
    return result


def wall_feedback(store, *, target=None, heights=None, remaining_attempts=None, max_cells=None):
    if heights is not None and not isinstance(heights, dict):
        raise ValueError('expected named wall heights')
    receipt, source = verified_solution(store, verify_fields=True)
    spec = store.verify_spec_snapshot_integrity()['spec']
    if spec['physics']['turbulence'] == 'laminar':
        return dict(status='not_applicable', reason='laminar', source=source)
    if ((store.get_recovery_state() or {}).get('halted') or any(s['stop']!='converged' for s in receipt['stages'])):
        return dict(status='blocked', reason='unqualified_trial', source=source)
    cfg = (spec.get('mesh_intent') or {}).get('recipe', {})
    if target is None:
        target = cfg.get('target_p95', 1.)
    if remaining_attempts is not None and remaining_attempts < 0:
        raise ValueError('nonnegative remesh budget required')
    if max_cells is not None and max_cells <= 0:
        raise ValueError('positive cell budget required')
    if 'remaining_attempts' in cfg:
        limit = cfg['remaining_attempts']
        remaining_attempts = limit if remaining_attempts is None else min(limit, remaining_attempts)
    if 'max_cells' in cfg:
        limit = cfg['max_cells']
        max_cells = limit if max_cells is None else min(limit, max_cells)
    first_height = cfg.get('first_height_m') if spec['source']['kind'] == 'cad' else None
    root = store.run_dir/'solve/final'
    result = _wall_measurements(root, spec, target, heights or {}, first_height)
    count = receipt['pair']['cell_count']
    if heights:
        # A per-role what-if need not describe a single shared prism control.
        supplied = {heights.get(role, first_height) for role in result}
        first_height = supplied.pop() if len(supplied) == 1 else None
    decision = _wall_decision(result, count, remaining_attempts, max_cells, first_height)
    return dict(**decision, walls=result, source=source, target_p95=target,
                cell_count=count, weighting='face_count', assumption='low_re_constant_friction_velocity',
                case_sha256=receipt['cas_sha256'], data_sha256=receipt['dat_sha256'])


def _wall_samples(root, spec):
    with h5py.File(root/'final.cas.h5','r') as case:
        mesh = case['meshes/1']
        spans = zone_ranges(mesh)
        topology = mesh['faces/zoneTopology']
        walls = {z for z,t in zip(topology['name'].asstr()[0].split(';'), topology['zoneType'][:], strict=True) if t==3}
    roles = {r:b['zone'] for r,b in spec['expanded_boundaries'].items() if b['kind']=='wall'}
    if not walls or set(roles.values()) != walls or len(roles) != len(walls):
        raise ValueError('wall binding mismatch')
    field = read_cff_face_field_merged(root/'final.dat.h5','SV_WALL_YPLUS')
    values = field['values']
    if not field['has_explicit_ids'] or values.ndim != 1:
        raise ValueError('missing wall face IDs')
    result = {}
    for role, zone in roles.items():
        span, interior = spans[zone]
        if interior or span.start < 0 or span.stop <= span.start or span.stop > len(values):
            raise ValueError('missing wall coverage')
        result[role] = (zone, values[span])
    return result


def _wall_measurements(root, spec, target, heights, first_height, *, include_samples=False):
    samples = _wall_samples(root, spec)
    if heights.keys() - samples.keys():
        raise ValueError('wall binding mismatch')
    result = {}
    for role, (zone, values) in samples.items():
        result[role] = dict(zone=zone, **layer_advice(values, target=target,
                                                     first_height_m=heights.get(role, first_height)))
        if include_samples:
            result[role]['samples'] = values.tolist()
    return result
