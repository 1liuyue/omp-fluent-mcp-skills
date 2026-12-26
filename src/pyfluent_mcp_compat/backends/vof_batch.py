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
    run_stage(session, dict(iterations=count), log, collect=False)
    guard()
    if _counter(session) != target:
        raise ValueError('vof_batch_counter_mismatch')
    progress = iterations(log, count, stage['monitor']['residual_limits'])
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
                reports=end, reloaded=repeated, baseline=baseline, inventory=audit, fields=saved['phase_fields'])
