"""Prepare independent public resilience runs. No grant activation, no solver calls."""
import json
import tempfile
from pathlib import Path

from demo.tier_b_inputs import prepare_project
from demo.tier_b_live import ROOT, _call
from omp_platform.project import register_input_file
from pyfluent_mcp_compat.server import OmpMcpServer


def prepare(root, mode):
    large = mode == 'scale'
    project = prepare_project(root / mode, next((ROOT/'tier-b').glob('01-*')),
                              resolution=(1250, 800) if large else None)
    path = project / 'project.json'
    spec = json.loads(path.read_bytes())
    solution = spec['solution']
    solution['coupling'] = 'SIMPLE'
    monitor = dict(batch_iterations=2 if large else 10, window=3, consecutive=2,
                   absolute_tol_kg_s=1e-10, relative_tol=.001, residual_limits=solution['residual_criteria'],
                   max_sample_age_s=60, segment_batches=4 if mode == 'restart' else 12, resample_attempts=2,
                   observables={'entry_pressure': dict(role='inlet', field='pressure_pa', absolute_tol=1e-7, relative_tol=.001)})
    actions = ['solve', 'qualify']
    if mode == 'recovery':
        solution['initial_relaxation'] = {'urf_pressure': .001}
        monitor.update(stagnation_drop=.02, recovery=[{'urf_pressure': .25}])
        actions.append('recover')
    solution['stages'] = [dict(iterations=4 if large else 1200, monitor=monitor)]
    spec['resources'].update(max_wall_seconds=1200, min_free_disk_gb=2.)
    spec['origin'] = 'M2 public software trial only: ' + mode
    path.write_text(json.dumps(spec, indent=2), encoding='utf-8')
    prompt = project/'work'/'intent.md'
    prompt.write_text('Public software trial, not physical certification.\n' + json.dumps(spec), encoding='utf-8')
    register_input_file(project, prompt, category='prompts')
    server = OmpMcpServer(allowed_roots=[root])
    run = project / 'runs' / (root.name + '-' + mode)
    args = {'run_dir': str(run)}
    _call(server, 'create_run', **args, decision=spec['origin'])
    _call(server, 'set_workflow_phase', **args, layer='frame')
    proposal = server.call_tool('grant_manage', {**args, 'action':'propose', 'scope':'write-approved', 'allow_actions': actions})
    if proposal['status'] != 'pending-human':
        raise ValueError(proposal)
    print(run.relative_to(ROOT.parent), proposal['challenge_nonce'], flush=True)


if __name__ == '__main__':
    (ROOT/'.runs').mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='m2-', dir=ROOT/'.runs'))
    for mode in ('recovery', 'restart', 'scale'):
        prepare(root, mode)
