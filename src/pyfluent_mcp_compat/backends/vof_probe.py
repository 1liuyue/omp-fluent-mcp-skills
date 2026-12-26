"""Isolated diagnostic pair replay and SST initialization. Never publish a final solution."""
from __future__ import annotations

import json
import math
import shutil

import h5py
import numpy as np

from omp_platform.post.cff_pair import cell_shards, read_cell_field
from omp_platform.post.vof_readback import audit_initial_pair
from omp_platform.security import resolve_confined_path
from omp_platform.store import sha256_file
from omp_platform.tx.vof import compile_field_patch
from omp_platform.tx.vof_probe import parent
from ..vof_native import inspect_case
from .shared_boundaries import setting_node
from .vof_contrast import verify_cutoff, observe
from .vof_initial import _binding, _zero
from .vof_monitors import monitors
from .vof_static import apply_pressure, verify_static


def turbulence(data, count, seed, limit, *, initial):
    if type(limit) not in (float, int) or not math.isfinite(limit) or limit <= seed['target_max_ratio']:
        raise ValueError('vof_invalid_viscosity_limit')
    with h5py.File(data, 'r') as f:
        def read(key):
            group = f['results/1/phase-1/cells/' + key]
            cell_shards(group, count)
            x = read_cell_field(group)
            if x.shape != (count,) or not np.isfinite(x).all() or x.min() <= 0:
                raise ValueError('vof_invalid_sst:' + key)
            return x

        k = read('SV_K')
        omega = read('SV_O')
        ratio = read('SV_MU_T') / read('SV_MU_LAM')
    if not np.isfinite(ratio).all():
        raise ValueError('nonfinite_viscosity_ratio')
    result = dict(cells=count, viscosity_limit=limit, k_range=[float(k.min()), float(k.max())],
                  omega_range=[float(omega.min()), float(omega.max())],
                  ratio_range=[float(ratio.min()), float(ratio.max())],
                  at_limit=int(np.count_nonzero(ratio >= limit * (1. - 1.e-8))))
    if initial and (result['at_limit'] or not np.allclose(k, seed['k_m2_s2'], rtol=1.e-6, atol=0.)
                    or not np.allclose(omega, seed['omega_s_inv'], rtol=1.e-6, atol=0.)):
        raise ValueError(f'vof_sst_seed_mismatch:{result}')
    return result


def _start(session, plan, guard, root):
    ref = parent(guard.store, plan)
    matrix = plan.context['capabilities']
    if (ref != plan.context['vof_parent'] or str(matrix['build_id']) != '10192'
            or matrix['product_version'] != '24.2.0' or matrix['service_pack'] != 0
            or any(matrix[k] != v for k, v in ref['host'].items())
            or plan.context['session'] != dict(dimension=3, cores=2, mode='solver')):
        raise ValueError('vof_diagnostic_host_mismatch')
    run = guard.store.run_dir
    files = {}
    for key, name in [('case', 'source.cas.h5'), ('data', 'source.dat.h5')]:
        item = ref['files'][key]
        src = resolve_confined_path(run / item['rel_path'], [run], must_exist=True)
        dst = root / name
        shutil.copyfile(src, dst)
        if sha256_file(dst) != item['sha256']:
            raise ValueError('vof_diagnostic_copy_changed')
        files[key] = dst

    def reload_original():
        guard()
        session.settings.file.read_case_data(file_name=str(files['case']))
        if session.application_runtime.is_solution_data_available() is not True:
            raise ValueError('vof_diagnostic_missing_initial_data')
        _zero(session)
        if any(sha256_file(path) != ref['files'][k]['sha256'] for k, path in files.items()):
            raise ValueError('vof_diagnostic_copy_changed')

    spec = plan.spec_ir.extras
    origin = inspect_case(run / ref['files']['case']['rel_path'], spec,
                          data=run / ref['files']['data']['rel_path'])
    if (origin['case_build'] != str(matrix['build_id']) or origin['case_version'] != '24.2'
            or origin['hashes'] != {key: ref['files'][key]['sha256'] for key in files}):
        raise ValueError('vof_origin_mismatch')
    reload_original()
    prior = _binding(session, spec, origin)
    return ref, origin, prior, reload_original


def _volumes(reports, audit, spec, reference):
    for role, row in audit['regions'].items():
        for phase, total in row['phase_volume_m3'].items():
            value = reports['phase_volume_m3'][role][phase]
            if not math.isclose(value, total, abs_tol=1.e-14, rel_tol=1.e-6):
                raise ValueError(f'vof_inventory_mismatch:{role}:{phase}:{value}:{total}')
    axis = 'xyz'.index(next(iter(spec['measurements'].values()))['field'][0])
    span = reference['bbox_m']
    if not span['min'][axis] <= reports['position_m']['min'] <= reports['position_m']['max'] <= span['max'][axis]:
        raise ValueError('vof_iso_outside_mesh')


def run_probe(session, plan, guard):
    run = guard.store.run_dir
    root = resolve_confined_path(run / 'setup' / 'physics' / guard.tx_id, [run], must_exist=False)
    root.mkdir(parents=True, exist_ok=False)
    spec = plan.spec_ir.extras
    ref, origin, prior, reload_original = _start(session, plan, guard, root)
    reference = ref['reference']
    if 'prepare_vof' not in plan.normalized_patch:
        from .vof_batch import run_batch
        return run_batch(session, plan, guard, root, ref, origin, prior)
    mapping = verify_cutoff(session, spec, root, plan.ops[1].params, origin, reload_original, guard)
    (root / 'cutoff.json').write_text(json.dumps(mapping, indent=2), encoding='utf8')
    seed = plan.ops[2].params
    limit = session.rp_vars('turb-viscosity/max-limit')
    if session.rp_vars('mp/turb/local-init?') is not False:
        raise ValueError('vof_turbulence_override')
    init = session.settings.solution.initialization
    for name, value in [('k', seed['k_m2_s2']), ('omega', seed['omega_s_inv'])]:
        guard()
        setting_node(init.defaults[name], value, True, 'defaults.' + name)
    field = compile_field_patch(spec, reference['bbox_m'], reference['separating_planes_m'])
    log = root / 'initialization.trn'
    session.transcript.start(file_name=str(log), write_to_stdout=False)
    try:
        # The original, hash-bound Case already owns this compiled field function.
        guard()
        init.standard_initialize()
        _zero(session)
        guard()
        init.patch.calculate_patch(**field['command'])
        _zero(session)
        static = spec['vof'].get('static_initialization')
        if static:
            apply_pressure(session, plan, reference, guard)
        reports = monitors(session, spec, guard, write=True)
        (root / 'reports.json').write_text(json.dumps(reports, indent=2), encoding='utf8')
        case = root / 'prepared.cas.h5'
        data = root / 'prepared.dat.h5'
        guard()
        session.settings.file.write_case_data(file_name=str(case))
        pressure = {}
        if static:
            group_ids = tuple(origin['phase_fields']['fields'][spec['vof'][p]]['group']
                              for p in ('primary', 'secondary'))
            pressure['saved'] = verify_static(session, spec, reference, data, group_ids, reports)
        _zero(session)
        guard()
        session.settings.file.read_case_data(file_name=str(case))
        _zero(session)
        if session.application_runtime.is_solution_data_available() is not True:
            raise ValueError('vof_preparation_reload_missing')
        repeated = monitors(session, spec, guard, write=False)
        check = root / 'check.dat.h5'
        guard()
        session.settings.file.write_data(file_name=str(check))
        if static:
            pressure['reloaded'] = verify_static(session, spec, reference, check, group_ids, repeated, compare=data)
    finally:
        session.transcript.stop()
    text = log.read_text(encoding='utf8', errors='replace').lower()
    if 'turbulent viscosity limited' in text:
        raise ValueError('vof_initialization_limited')
    if session.rp_vars('turb-viscosity/max-limit') != limit:
        raise ValueError('vof_sst_limit_changed')
    saved = inspect_case(case, spec, data=data)
    fields = saved['phase_fields']
    if (not fields['properties_match'] or not fields['closure_within_tolerance']
            or _binding(session, spec, saved) != prior):
        raise ValueError('vof_preparation_binding_drift')
    final = observe(session, spec, saved, root / 'prepared.txt', spec['vof']['cutoff'])
    if final['other_limits'] != mapping['samples'][0]['other_limits']:
        raise ValueError('vof_preparation_cutoff_drift')
    groups = tuple(fields['fields'][spec['vof'][k]]['group'] for k in ('primary', 'secondary'))
    audit = audit_initial_pair(case, groups, spec, reference)
    _volumes(reports, audit, spec, reference)
    _volumes(repeated, audit, spec, reference)
    for key in ('min', 'max', 'area_average'):
        if not math.isclose(reports['position_m'][key], repeated['position_m'][key], abs_tol=1.e-7):
            raise ValueError('vof_preparation_surface_changed')
    k = {label: turbulence(path, fields['cells'], seed, limit, initial=True)
         for label, path in [('saved', data), ('reloaded', check)]}
    _zero(session)
    return dict(vof_checks_verified=True, iterations=0, qualified=False, ready_for_batch=True,
                parent_tx_id=ref['tx_id'], case_sha256=saved['hashes']['case'], data_sha256=saved['hashes']['data'],
                cutoff=mapping, turbulence=k, seed=seed, initial=audit, reports=reports, reloaded=repeated,
                **(dict(static_pressure=pressure) if static else {}))
