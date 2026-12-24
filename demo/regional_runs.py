"""Prepare a fresh regional benchmark or submit an independently approved Run."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from omp_platform.project import check_project
from pyfluent_mcp_compat.server import OmpMcpServer
from demo.tier_b_live import _call


def prepare(project: Path, *, extra_actions=()):
    project = project.resolve(strict=True)
    if check_project(project)['route'] != 'regional_solve':
        raise ValueError('Require a regional_solve benchmark project')
    server = OmpMcpServer(allowed_roots=[project])
    run = project / 'runs' / ('benchmark-' + uuid4().hex)
    args = dict(run_dir=str(run))
    created = _call(server, 'create_run', **args, decision='Regional thermal benchmark')
    _call(server, 'set_workflow_phase', **args, layer='frame')
    actions = list(dict.fromkeys([*created['required_actions'], *extra_actions]))
    proposal = server.call_tool('grant_manage', dict(args, action='propose', scope='write-approved',
                                                     allow_actions=actions))
    if proposal['status'] != 'pending-human':
        raise ValueError(proposal)
    return dict(**args, status=proposal['status'], actions=proposal['allow_actions'],
                approval_command=proposal['approval_command'] + ' --require-tty')


def submission_context(run: Path):
    run = run.resolve(strict=True)
    if run.parent.name != 'runs' or not run.name.startswith('benchmark-'):
        raise ValueError('Require a prepared benchmark Run')
    server = OmpMcpServer(backend_mode='pyfluent', allowed_roots=[run.parent.parent])
    args = dict(run_dir=str(run))
    status = _call(server, 'run_status', **args)
    if status['solve_job'] or status['transactions'] or status['artifacts']:
        raise ValueError(f'Benchmark already started; prepare a fresh Run: {run}')
    grant = status['active_grant']
    actions = check_project(run.parent.parent)['required_actions']
    if not grant or grant['scope'] == 'read-only' or not set(actions) <= set(grant['allow_actions']):
        raise ValueError(f"Pending independent {' + '.join(actions)} approval: {run}")
    if 'udf' in actions and grant.get('approval_method') not in {'oob-tty', 'oob-hmac-token'}:
        raise ValueError('UDF requires --require-tty or token approval')
    return server, args


def submit(run: Path):
    server, args = submission_context(run)
    _call(server, 'set_workflow_phase', **args, layer='solve')
    submitted = _call(server, 'solve_control', **args, action='submit')
    if submitted['job']['state'] != 'queued':
        raise ValueError('Benchmark not queued')
    subprocess.run([sys.executable, '-m', 'omp_fluent_mcp.worker', str(run)], check=True)
    return _call(server, 'flux_audit', **args, observed_metrics={})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', type=Path, metavar='PROJECT')
    mode.add_argument('--submit', type=Path, metavar='RUN')
    options = parser.parse_args()
    result = prepare(options.prepare) if options.prepare else submit(options.submit)
    print(json.dumps(result, indent=2, allow_nan=False))
    if options.submit and result['overall_verdict'] != 'EVIDENCE-COMPLETE':
        raise SystemExit(1)
