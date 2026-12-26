"""Bounded SP0 VOF diagnostics. No final solution, automatic retries or qualification."""
from __future__ import annotations

import json
import math

from ..security import resolve_confined_path
from .vof_static import compile_pressure
from ..store import sha256_file


PROBES = {'prepare_vof', 'probe_vof_batch'}


def sst_seed(spec):
    cfg = spec['vof']
    vent = spec['boundaries'][cfg['vent']]
    speeds = {abs(r['mrf']['omega_rad_s']) for r in spec['regions'].values() if r.get('mrf')}
    if spec['physics']['turbulence'] != 'sst-k-omega':
        raise ValueError('vof_requires_sst')
    if init := cfg.get('static_initialization'):
        if speeds or any(b.get('rotation') for b in spec['boundaries'].values()):
            raise ValueError('vof_stationary_motion')
        u_ref = init['sst_reference_velocity_m_s']
    else:
        if len(speeds) != 1:
            raise ValueError('vof_requires_one_sst_rotation_scale')
        length = spec.get('characteristic_length_m')
        if type(length) not in (int, float) or length <= 0:
            raise ValueError('vof_requires_characteristic_length')
        u_ref = speeds.pop() * length * .5
    ratio = vent['viscosity_ratio']
    k = 1.5 * (u_ref * vent['turbulence_intensity']) ** 2
    inverse_nu = max(m['density_kg_m3'] / m['viscosity_pa_s'] for m in spec['materials'].values())
    if not all(math.isfinite(x) and x > 0 for x in (u_ref, k, inverse_nu, ratio)):
        raise ValueError('invalid_sst_reference')
    omega = k * inverse_nu / ratio
    if not math.isfinite(omega) or omega <= 0:
        raise ValueError('invalid_sst_omega')
    return dict(reference_velocity_m_s=u_ref, k_m2_s2=k, omega_s_inv=omega, target_max_ratio=ratio)


def operations(spec, key):
    from .case_spec_ir import PatchOp

    if (key not in PROBES or spec.get('schema_version') != 3 or spec.get('execution') != 'regional_solve'
            or not spec.get('vof') or spec['source']['kind'] != 'mesh'
            or {'mesh', 'udf', 'study_point'}.intersection(spec) or spec['physics']['time_mode'] != 'steady'
            or spec['vof']['formulation'] != 'implicit' or spec['vof']['cutoff'] != 1.e-6):
        raise ValueError('vof_diagnostic_scope')
    measurements = spec['measurements']
    levels = {(x['iso_surface']['phase'], x['iso_surface']['value'], x['field'])
              for x in measurements.values() if x.get('iso_surface')}
    if (len(levels) != 1 or len(measurements) != 3
            or not all(x.get('iso_surface') for x in measurements.values())
            or {x['reduction'] for x in measurements.values()} != {'min', 'max', 'area_average'}):
        raise ValueError('vof_diagnostic_requires_three_iso_reports')
    stage = spec['solution']['stages'][0]
    batch = stage['monitor']['batch_iterations']
    if type(batch) is not int or not 1 <= batch <= min(10, stage['iterations']) or stage.get('boundary_updates'):
        raise ValueError('vof_diagnostic_batch_out_of_range')
    first = key == 'prepare_vof'
    ops = [PatchOp('load_case_data', 0, dict(from_patch='initialize_vof' if first else 'prepare_vof',
                                            mesh_sha256=spec['source']['sha256'], iterations=0))]
    if first:
        limit = spec['vof']['cutoff']
        ops.append(PatchOp('verify_implicit_cutoff', 5, dict(baseline=limit, writes=[limit / 2, limit],
                                                            route='volume_fraction_cutoff', restore=True)))
        ops.append(PatchOp('prepare_sst', 10, dict(**sst_seed(spec), method='standard',
                                                  patch=spec['vof']['patch'])))
        if spec['vof'].get('static_initialization'):
            ops.append(PatchOp('prepare_pressure', 15, compile_pressure(spec)))
    ops.append(PatchOp('verify_vof_monitors', 20, dict(measurements=measurements, vof=spec['vof'])))
    if not first:
        ops.append(PatchOp('probe_vof_batch', 30, dict(iterations=batch, discretization=stage['discretization'],
                                                       residual_limits=stage['monitor']['residual_limits'],
                                                       guard=spec['vof'].get('instability_guard'))))
    ops.append(PatchOp('verify_vof_diagnostic', 40, dict(reload=True, iterations=0 if first else batch)))
    return ops


def is_probe(plan):
    if len(plan.normalized_patch) != 1:
        return False
    key, flag = next(iter(plan.normalized_patch.items()))
    return (key in PROBES and flag is True and plan.expected_readback == {'vof_checks_verified': True}
            and plan.ops == operations(plan.spec_ir.extras, key))


def verified_preparation(observed, spec):
    if (observed.get('vof_checks_verified') is not True or observed.get('iterations') != 0
            or observed.get('qualified') is not False or observed.get('ready_for_batch') is not True):
        return False
    cfg = spec['vof']
    proof = observed['cutoff']
    rows = proof['samples']
    a = cfg['cutoff']
    values = [a, a / 2, a, a]
    if (proof['mapping_confirmed'] is not True or proof['rp_variable'] != 'vof/implicit-low-limit'
            or [r['raw'] for r in rows] != values or [r['report']['value'] for r in rows] != values
            or rows[0] != rows[3] or any(r['other_limits'] != rows[0]['other_limits']
                or len(r['other_limits']) != 3 or r['roles'] != {k: cfg[k] for k in ('primary', 'secondary')}
                for r in rows)):
        return False
    count = observed['initial']['cells_compared']
    if not count or count != spec['source']['cell_count']:
        return False
    if cfg.get('static_initialization') and not sst_seed(spec).items() <= observed['seed'].items():
        return False
    for name in ('saved', 'reloaded'):
        if init := cfg.get('static_initialization'):
            check = observed['static_pressure'][name]
            target = compile_pressure(spec)
            op = check['operating']
            if (check['cells'] != count or check['pressure_mode'] != init['pressure_mode']
                    or not 0 <= check['native_max_error_pa'] <= init['pressure_abs_tol_pa']
                    or not 0 <= check['cff_distribution_error_pa'] <= init['pressure_abs_tol_pa']
                    or not 0 <= check['peak_speed_m_s'] <= init['velocity_abs_tol_m_s']
                    or not 0 <= check['max_abs_closure_error'] <= 1.e-7
                    or op['method'] != target['operating_density_method'] or op['method_code'] != 0
                    or not math.isclose(op['density_kg_m3'], target['operating_density_kg_m3'])
                    or set(op['frames']) != set(spec['region_bindings'].values())
                    or any(v is not False for v in op['frames'].values())
                    or set(op['walls']) != {spec['bindings'][r]['zone'] for r, b in spec['boundaries'].items()
                                            if b['kind'] == 'wall'}
                    or any(v != 'Stationary Wall' for v in op['walls'].values())):
                return False
        state = observed['turbulence'][name]
        if (state['cells'] != count or state['at_limit'] != 0
                or not 0 < state['ratio_range'][0] <= state['ratio_range'][1] < state['viscosity_limit']):
            return False
    for name in ('reports', 'reloaded'):
        report = observed[name]
        if not math.isfinite(report['area_m2']) or report['area_m2'] <= 0:
            return False
        position = report['position_m']
        if not position['min'] <= position['area_average'] <= position['max']:
            return False
        zones = {spec['bindings'][cfg['vent']]['zone']} | {m['zone'] for m in spec['interface_bindings'].values()}
        if report['mass_flow_kg_s'].keys() != zones:
            return False
        for row in report['mass_flow_kg_s'].values():
            if (row.keys() != {'mixture', cfg['primary'], cfg['secondary']}
                    or not all(type(v) in (float, int) and math.isfinite(v) for v in row.values())
                    or (cfg.get('static_initialization') and any(
                        abs(v) > cfg['vent_mass_abs_tol_kg_s'] for v in row.values()))):
                return False
    return True


def parent(store, plan):
    """Recover only the latest committed predecessor in this Run. Never take a path from the caller."""
    from .saga import compute_preview_sha256
    from .case_spec_ir import CaseSpecIR

    if not is_probe(plan):
        raise ValueError('invalid_vof_diagnostic')
    anchor = store.verify_spec_snapshot_integrity()
    if not anchor.get('ok') or not anchor.get('anchored') or CaseSpecIR.from_raw(anchor['spec']) != plan.spec_ir:
        raise ValueError('invalid_vof_anchor')
    source = anchor['spec']['source']
    project = store.run_dir.parent.parent
    mesh = resolve_confined_path(project / source['rel_path'], [project / 'inputs'], must_exist=True)
    if sha256_file(mesh) != source['sha256']:
        raise ValueError('vof_mesh_changed')
    previous = plan.ops[0].params['from_patch']
    tx = next((t for t in reversed(store.list_transactions()) if t['layer'] == 'solve'
               and t['status'] == 'committed'), None)
    if not tx:
        raise ValueError('vof_no_committed_predecessor')
    req = json.loads(tx['request_json'])
    observed = json.loads(tx['readback_json'])
    meta = store.get_run_meta(flush_projections=False)
    binding = dict(req, layer='solve', run_id=meta['run_id'], spec_sha256=anchor['spec_sha256'])
    if (req['patch'] != {previous: True} or req['snapshot_sha256'] != anchor['snapshot_file_sha256']
            or compute_preview_sha256(binding) != tx['preview_sha256'] or observed.get('qualified') is not False):
        raise ValueError('vof_invalid_predecessor')
    first = previous == 'initialize_vof'
    if first:
        if (observed['source_sha256'] != source['sha256'] or not all(observed[k] is True for k in (
                'regional_topology_verified', 'regional_settings_verified', 'regional_case_reloaded',
                'phase_assignment_verified', 'volume_fraction_patch_verified', 'phase_inventory_verified',
                'zero_steps_verified'))):
            raise ValueError('vof_unverified_initialization')
        ref = req['compiled_ops'][2]['params']['reference']
        hashes = observed['vof_initial']['patch']
        roles = {'case': 'initial_case', 'data': 'initial_data'}
        stem = 'initial'
    else:
        if not verified_preparation(observed, anchor['spec']):
            raise ValueError('vof_preparation_incomplete')
        ref = req['context']['vof_parent']['reference']
        hashes = observed
        roles = {'case': 'vof_prepared_case', 'data': 'vof_prepared_data'}
        stem = 'prepared'
    if ref['source_sha256'] != source['sha256']:
        raise ValueError('vof_diagnostic_mesh_mismatch')
    paths = {}
    items = store.list_artifacts()
    for tag, ext in [('case', 'cas'), ('data', 'dat'), ('configured', None)]:
        if not first and ext is None:
            continue
        name = f'{stem}.{ext}.h5' if ext else 'configured.cas.h5'
        rel = f"setup/physics/{tx['tx_id']}/{name}"
        file = resolve_confined_path(store.run_dir / rel, [store.run_dir], must_exist=True)
        digest = hashes[tag + '_sha256'] if ext else observed['configured_case_sha256']
        role = roles.get(tag, 'configured_case')
        if (not digest or sha256_file(file) != digest or not any(
                a['rel_path'] == rel and a['role'] == role and not a['pruned']
                and a['producer'] == 'cfd_transaction' and a['sha256'] == digest for a in items)):
            raise ValueError('vof_diagnostic_parent_changed:' + tag)
        paths[tag] = dict(rel_path=rel, sha256=digest)
    caps = req['context']['capabilities']
    return dict(tx_id=tx['tx_id'], files=paths, reference=ref, preview_sha256=tx['preview_sha256'],
                host={k: caps[k] for k in ('product_version', 'build_id', 'profile_sha256', 'pyfluent_version')})


def register_probe(store, plan, tx_id, observed):
    first = 'prepare_vof' in plan.normalized_patch
    if first and not verified_preparation(observed, plan.spec_ir.extras):
        raise ValueError('vof_diagnostic_missing_preparation')
    from ..post.vof_guard import validate_progress
    budget = plan.ops[-1].params['iterations']
    if not first and not validate_progress(plan.spec_ir.extras, observed['progress'], observed['iterations'], budget):
        raise ValueError('vof_diagnostic_progress_mismatch')
    if (observed['qualified'] is not False
            or observed['parent_tx_id'] != plan.context['vof_parent']['tx_id']
            or parent(store, plan) != plan.context['vof_parent']):
        raise ValueError('vof_diagnostic_readback_mismatch')
    stem = 'prepared' if first else 'batch'
    root = store.run_dir / 'setup' / 'physics' / tx_id
    files = [('case', stem + '.cas.h5'), ('data', stem + '.dat.h5')]
    if not first:
        files.append(('transcript', 'iterations.trn'))
        for sample in observed['progress'].get('samples', ()):
            for ext, key in [('dat.h5', 'data'), ('trn', 'transcript')]:
                name = f"step-{sample['iteration']}.{ext}"
                path = resolve_confined_path(root / name, [store.run_dir], must_exist=True)
                if sha256_file(path) != sample[key + '_sha256']:
                    raise ValueError('vof_guard_file_changed')
                store.register_artifact(path=path, role='vof_step_' + key, producer='cfd_transaction')
    for key, name in files:
        path = resolve_confined_path(root / name, [store.run_dir], must_exist=True)
        if sha256_file(path) != observed[key + '_sha256']:
            raise ValueError('vof_diagnostic_file_changed')
        store.register_artifact(path=path, role=f'vof_{stem}_{key}', producer='cfd_transaction')


def probe_history(store, artifacts, tx_id):
    """Expose a contiguous, hash-verified diagnostic chain after the initial pair."""
    from .saga import compute_preview_sha256

    anchor = store.verify_spec_snapshot_integrity()
    if not anchor.get('anchored') or not anchor.get('ok') or store.has_unresolved_transactions():
        return []
    meta = store.get_run_meta(flush_projections=False)
    records = []
    for tx in store.list_transactions():
        if tx['layer'] != 'solve' or tx['status'] != 'committed':
            continue
        request = json.loads(tx['request_json'])
        first = not records
        expected = 'prepare_vof' if first else 'probe_vof_batch'
        if request.get('patch') != {expected: True} or len(records) == 2:
            continue
        if request['context'].get('vof_parent', {}).get('tx_id') != tx_id:
            continue
        payload = dict(request, layer='solve', run_id=meta['run_id'], spec_sha256=anchor['spec_sha256'])
        result = json.loads(tx['readback_json'])
        if (compute_preview_sha256(payload) != tx['preview_sha256']
                or request['snapshot_sha256'] != anchor['snapshot_file_sha256']
                or result.get('parent_tx_id') != tx_id or result.get('vof_checks_verified') is not True
                or result.get('qualified') is not False
                or (first and not verified_preparation(result, anchor['spec']))):
            break
        tx_id = tx['tx_id']
        stem = 'prepared' if first else 'batch'
        names = {'case': stem + '.cas.h5', 'data': stem + '.dat.h5'}
        if not first:
            names['transcript'] = 'iterations.trn'
        if any(not any(a['role'] == f'vof_{stem}_{role}' and a['hash_verified'] and not a['pruned']
                       and a['producer'] == 'cfd_transaction'
                       and a['rel_path'] == f'setup/physics/{tx_id}/{name}'
                       and a['sha256'] == result[role + '_sha256'] for a in artifacts)
               for role, name in names.items()):
            break
        if not first and anchor['spec']['vof'].get('instability_guard'):
            from ..post.vof_guard import validate_progress
            budget = request['compiled_ops'][-1]['params']['iterations']
            if not validate_progress(anchor['spec'], result['progress'], result['iterations'], budget):
                break
            verified = {a['rel_path']: a['sha256'] for a in artifacts if a['hash_verified']
                        and not a['pruned'] and a['producer'] == 'cfd_transaction'}
            if any(verified.get(f"setup/physics/{tx_id}/step-{r['iteration']}.{ext}") != r[key + '_sha256']
                   for r in result['progress']['samples'] for ext, key in [('dat.h5', 'data'), ('trn', 'transcript')]):
                break
        records.append(dict(tx_id=tx_id, scope=expected, session_cores=request['context']['session']['cores'],
                            readback=result))
    return records
