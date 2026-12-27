"""One qualification batch on a separately verified initial pair, never a production solve."""
from __future__ import annotations

import math

from omp_platform.post import parse_fluent_trn
from omp_platform.post.vof_balance import inventory
from omp_platform.store import sha256_file
from omp_platform.tx.vof_probe import sst_seed
from ..vof_native import inspect_case
from ..vof_reopen import _counter
from .steady import apply_stage, numerics, run_stage, stage_result
from .vof_contrast import observe
from .vof_initial import _binding, _zero
from .vof_monitors import monitors
from .vof_probe import _volumes, turbulence


def iterations(path, limit, criteria):
    rows = []
    result = stage_result(path, limit)
    parsed = parse_fluent_trn(path, on_residual=rows.append)
    rows = [r for r in rows if r['iter'] != 0]
    if (result['completed'] != limit or result['initial_iteration'] != 0 or parsed['divergence_flags']
            or [row['iter'] for row in rows] != list(range(1, limit + 1))
            or any(set(r['values']) != set(criteria) or any(not math.isfinite(x) or x < 0
                   for x in r['values'].values()) for r in rows)):
        raise ValueError('vof_batch_progress_mismatch')
    return dict(rows=rows, stop=result['stop'], pathology=result['pathology'],
                residuals_within_limits=all(rows[-1]['values'][k] <= v for k, v in criteria.items()))


def _groups(saved):
    fields = saved['phase_fields']
    if not fields['properties_match'] or not fields['closure_within_tolerance']:
        raise ValueError('vof_batch_phase_fields_invalid')
    return {p: item['group'] for p, item in fields['fields'].items()}


def guarded_steps(session, spec, guard, root, reference, groups, log, start, *, wall_monitor=None):
    from omp_platform.post.vof_guard import flow_fields, stopping_reasons

    stage = spec['solution']['stages'][0]
    policy = stage['monitor']
    cfg = spec['vof']
    samples, rows, pathology = [], [], []
    with log.open('xb') as combined:
        for index in range(1, policy['batch_iterations'] + 1):
            trace = root / f'step-{index}.trn'
            guard()
            run_stage(session, dict(iterations=1), trace, collect=False)
            combined.write(trace.read_bytes() + b'\n')
            combined.flush()
            guard()
            step = stage_result(trace, 1)
            if (step['initial_iteration'] != index - 1 or step['completed'] != 1
                    or _counter(session) != dict(iterations=index, flow_time_s=0.)):
                raise ValueError('vof_guard_counter_mismatch')
            row = step['last']
            if (row['iter'] != index or row['values'].keys() != policy['residual_limits'].keys()
                    or any(not math.isfinite(x) or x < 0 for x in row['values'].values())):
                raise ValueError('vof_guard_residual_mismatch')
            rows.append(row)
            if step['pathology']:
                pathology.append(step['pathology'])
            path = root / f'step-{index}.dat.h5'
            guard()
            session.settings.file.write_data(file_name=str(path))
            _, state = flow_fields(path, reference['cells'], groups, wall_monitor=wall_monitor)
            reports = monitors(session, spec, guard, write=False)
            drift = {p: sum(r[p] for r in reports['phase_volume_m3'].values()) / initial - 1.
                     for p, initial in reference['phase_volume_m3'].items()}
            reasons = stopping_reasons(cfg, [x['values']['continuity'] for x in rows],
                                       state['peak_speed_m_s'], drift)
            displacement = {key: reports['position_m'][key] - value for key, value in start['position_m'].items()}
            samples.append(dict(**state, iteration=index, reasons=reasons, relative_volume_change=drift,
                                surface_displacement_m=displacement,
                                reports=reports, data_sha256=sha256_file(path), transcript_sha256=sha256_file(trace)))
            if reasons or step['stop'] == 'converged':
                break
    stop = 'instability_guard' if reasons else step['stop']
    return dict(rows=rows, samples=samples, stop=stop, pathology=pathology,
                residuals_within_limits=all(rows[-1]['values'][k] <= v for k, v in policy['residual_limits'].items()))


def run_batch(session, plan, guard, root, ref, origin, prior):
    spec = plan.spec_ir.extras
    seed = sst_seed(spec)
    cfg = spec['vof']
    stage = spec['solution']['stages'][0]
    count = plan.ops[-1].params['iterations']
    target = dict(iterations=count, flow_time_s=0.)
    ceiling = session.rp_vars('turb-viscosity/max-limit')
    reference = ref['reference']
    before = observe(session, spec, origin, root / 'before.txt', cfg['cutoff'])
    start = monitors(session, spec, guard, write=False)
    case0, data0 = (guard.store.run_dir / ref['files'][key]['rel_path'] for key in ('case', 'data'))
    baseline = inventory(case0, data0, spec, _groups(origin), reference, start)
    _volumes(start, baseline, spec, reference)
    if any(abs(error) > 1.e-10 for row in baseline['report_plus_cff_kg_s'].values() for error in row.values()):
        raise ValueError('vof_initial_mass_report_mismatch')
    check = root / 'prior.dat.h5'
    guard()
    session.settings.file.write_data(file_name=str(check))
    zero = turbulence(check, origin['cells'], seed, ceiling, initial=True)
    stationary = {}
    if cfg.get('static_initialization'):
        from .vof_static import verify_static
        stationary['static_pressure'] = verify_static(session, spec, reference, check,
                                                       tuple(_groups(origin).values()), start, compare=data0)
    if (not baseline['balance']['primary_volume_within_tolerance']
            or any(sha256_file(guard.store.run_dir / v['rel_path']) != v['sha256'] for v in ref['files'].values())):
        raise ValueError('vof_diagnostic_prior_changed')
    guard()
    numerics(session, spec['solution'])
    guard()
    apply_stage(session, stage)
    log = root / 'iterations.trn'
    _zero(session)
    guard()
    if cfg.get('instability_guard'):
        from omp_platform.post.vof_wall import WallMonitor
        phase_groups = _groups(origin)
        monitor = WallMonitor(case0, spec, phase_groups[cfg['primary']])
        progress = guarded_steps(session, spec, guard, root, reference, tuple(phase_groups.values()), log, start,
                                 wall_monitor=monitor)
        count = target['iterations'] = len(progress['rows'])
    else:
        run_stage(session, dict(iterations=count), log, collect=False)
        progress = iterations(log, count, stage['monitor']['residual_limits'])
    guard()
    if _counter(session) != target:
        raise ValueError('vof_batch_counter_mismatch')
    end = monitors(session, spec, guard, write=False)
    case, data = root / 'batch.cas.h5', root / 'batch.dat.h5'
    guard()
    session.settings.file.write_case_data(file_name=str(case))
    saved = inspect_case(case, spec, data=data)
    groups = _groups(saved)
    if groups != _groups(origin):
        raise ValueError('vof_batch_phase_drift')
    audit = inventory(case, data, spec, groups, reference, end)
    _volumes(end, audit, spec, reference)
    post = turbulence(data, saved['cells'], seed, ceiling, initial=False)
    guard()
    session.settings.file.read_case_data(file_name=str(case))
    if (session.application_runtime.is_solution_data_available() is not True or _counter(session) != target
            or _binding(session, spec, saved) != prior or session.rp_vars('turb-viscosity/max-limit') != ceiling):
        raise ValueError('vof_batch_reload_mismatch')
    if cfg.get('static_initialization'):
        from .vof_static import compile_pressure, operating_state
        if operating_state(session, spec, compile_pressure(spec)) != stationary['static_pressure']['operating']:
            raise ValueError('vof_static_operating_state_changed')
    final = observe(session, spec, saved, root / 'batch.txt', cfg['cutoff'])
    if before['other_limits'] != final['other_limits']:
        raise ValueError('vof_batch_cutoff_changed')
    repeated = monitors(session, spec, guard, write=False)
    _volumes(repeated, audit, spec, reference)
    if _counter(session) != target:
        raise ValueError('vof_batch_counter_changed')
    return dict(vof_checks_verified=True, qualified=False, scope='first_batch_only', parent_tx_id=ref['tx_id'],
                iterations=count, flow_time_s=target['flow_time_s'], transcript_sha256=sha256_file(log),
                case_sha256=saved['hashes']['case'], data_sha256=saved['hashes']['data'],
                cutoff=final, turbulence=dict(before=zero, after=post), progress=progress, start=start,
                reports=end, reloaded=repeated, baseline=baseline, inventory=audit, fields=saved['phase_fields'], **stationary)
