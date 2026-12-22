"""Prepare or enqueue public monitored regressions. Never activates a grant."""
from pathlib import Path
import argparse
import json
import tempfile

from demo.tier_b_inputs import prepare_project
from demo.tier_b_live import ROOT, _call, assess
from omp_platform.post.solve_evidence import verified_solution
from omp_platform.store import RunStore
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.profile import record_qualification
from omp_platform.project import register_input_file
from pyfluent_mcp_compat.server import OmpMcpServer


def prepare(root):
    server = OmpMcpServer(allowed_roots=[root])
    for definition in sorted((ROOT / 'tier-b').glob('0[12]-*')):
        project = prepare_project(root, definition)
        path = project / 'project.json'
        spec = json.loads(path.read_bytes())
        thermal = spec['source']['dimension'] == 2
        limits = dict.fromkeys(['continuity', 'x-velocity', 'y-velocity'], 1e-6 if thermal else .001)
        if thermal:
            spec['physics']['energy'] = True
            spec['materials']['working'].update(specific_heat_j_kg_k=1000., thermal_conductivity_w_m_k=.02)
            for bc in spec['boundaries'].values():
                bc.update(heat_flux_w_m2=1.) if bc['kind'] == 'wall' else bc.update(temperature_k=300.)
            spec['acceptance']['energy_balance_rel_tol'] = .01
            spec['figures'] = ['contour_2d']
            spec['solution']['residual_criteria']['energy'] = 1e-10
            limits = spec['solution']['residual_criteria']
        else:
            limits.update({'z-velocity': .001, 'k': .001, 'omega': .001, 'h2o': .001, 'o2': .001})
            spec['acceptance']['species_absolute_tol_kg_s'] = 1e-12
            spec['figures'] = ['geometry_locator_sections', 'multi_branch_shared_colorbar', 'boundary_layer_yplus_panel']
        spec['solution']['stages'][0]['monitor'] = dict(batch_iterations=10, window=2, consecutive=2,
            absolute_tol_kg_s=1e-10, relative_tol=.001, residual_limits=limits, max_sample_age_s=60)
        spec['resources'].update(max_wall_seconds=900, min_free_disk_gb=1.)
        spec['origin'] = 'M2 regression: supersedes baseline thermal conditions; SP0 defaults except declared settings'
        path.write_text(json.dumps(spec, indent=2), encoding='utf-8')
        ref = project / 'work' / 'control.json'
        ref.write_text(json.dumps({'thermal': thermal, 'reference': {'power_w': 2., 'rise_k': 2., 'rise_tol': .02}
                                    if thermal else {'tracer': 'h2o', 'signed_flux_rel_tol': .005},
                                    'intent': 'M2 monitored steady software regression; no physical signoff'}))
        register_input_file(project, ref, category='reference')
        run = project / 'runs' / (root.name + '-' + definition.name[:2])
        args = {'run_dir': str(run)}
        _call(server, 'create_run', **args, decision=spec['origin'])
        _call(server, 'set_workflow_phase', **args, layer='frame')
        proposal = server.call_tool('grant_manage', {**args, 'action':'propose', 'scope':'write-approved',
                                                       'allow_actions':['solve', 'qualify', 'deliver']})
        if proposal['status'] != 'pending-human':
            raise ValueError(proposal)
        print(run, proposal['challenge_nonce'])


def qualify_adjustment(control, trial):
    """Publish only the exercised value, not a convergence or recovery claim."""
    observations = []
    for run in [control, trial]:
        store = RunStore(run)
        active = store.get_active_grant()
        if not active or not {'solve','qualify','deliver'} <= set(active['allow_actions']):
            raise ValueError('Qualification grant required')
        spec = store.verify_spec_snapshot_integrity()['spec']
        receipt, source = verified_solution(store, verify_fields=True)
        result = assess(store.run_dir, spec, receipt)
        if result['verdict'] != MECHANICAL_MAX_VERDICT.value:
            raise ValueError('Independent reference check failed')
        change = spec['solution'].pop('initial_relaxation', None)
        observations.append((spec,change,receipt,source))
    baseline, original, default, former = observations[0]
    actual = receipt['methods']['adjustment']
    import h5py
    import re
    def saved_controls(run):
        with h5py.File(Path(run)/'solve/final/final.cas.h5','r') as case:
            raw = case['settings/Rampant Variables'][0]
        return {key.decode():float(value) for key,value in re.findall(rb'^\((pressure|mom)/relax ([0-9.eE+-]+)\)',raw,re.M)}
    def before(methods):
        return methods.get('relaxation_before_solve',methods.get('relaxation'))['under_relaxation']
    base = before(default['methods'])
    saved, prior = saved_controls(trial), saved_controls(control)
    if (actual['name'] != 'urf_pressure' or saved.get('pressure') != actual['observed'] or prior.get('pressure') != actual['before']
            or prior.get('mom') != base['mom'] or saved.get('mom') != base['mom']):
        raise ValueError('Stored control values disagree with live adjustment')
    if (baseline != spec or original or change != {actual['name']:actual['observed']}
            or base != before(receipt['methods'])
            or default['stages'][0]['batches'][0]['last']==receipt['stages'][0]['batches'][0]['last']):
        raise ValueError('Missing isolated operating difference')
    tx = next(t for t in store.list_transactions() if t['tx_id']==source['tx_id'])
    binding = json.loads(tx['request_json'])['context']['capabilities']
    result.update(run_id=store.run_dir.name, live_solve=True, tx_id=source['tx_id'],
                  tested_utc=source['recorded_utc'], profile_sha256=binding['profile_sha256'],
                  operation_only='set_relaxation', baseline=former, observed=actual, saved=saved, prior=prior)
    path = store.run_dir/'solve'/'qualification.json'
    path.write_text(json.dumps(result,indent=2,allow_nan=False),encoding='utf-8')
    store.register_artifact(path=path,role='qualification',producer='tier_b')
    record_qualification(store)
    return result['observed']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--submit', type=Path)
    args = parser.parse_args()
    if args.submit:
        root = args.submit.resolve()
        if root.parent != ROOT / '.runs' or not root.name.startswith('m2-'):
            parser.error('expected a prepared public run root')
        server = OmpMcpServer(backend_mode='pyfluent', allowed_roots=[root])
        for db in sorted(root.rglob('runs/*/.evidence/state.db')):
            run = db.parents[1]
            _call(server, 'set_workflow_phase', run_dir=str(run), layer='solve')
            print(_call(server, 'solve_control', run_dir=str(run), action='submit'))
    else:
        (ROOT / '.runs').mkdir(exist_ok=True)
        prepare(Path(tempfile.mkdtemp(prefix='m2-', dir=ROOT / '.runs')))
