"""Qualify the saved stack velocity and its scoped derivatives without Fluent."""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import psutil

from postprocess_budget import GiB, bounded_worker, host
from probe_cff_pressure import PROJECT, ROOT, adapter, baseline_inputs, cff_metadata, event, load, now, save

SCRIPT = Path(__file__).resolve()
PKG_SRC = ROOT / 'packages/omp-fluent-mcp/src'
SOURCE = ROOT / 'scripts/cff_velocity_source.py'
WORKER = PKG_SRC / 'omp_platform/render/fluent_viz_worker.py'
DPF_PYTHON = ROOT / '.venv-dpf/Scripts/python.exe'
VELOCITY = ('SV_U', 'SV_V', 'SV_W')
EVIDENCE = {
    'native': 'derived/velocity-native.json', 'dpf': 'derived/velocity-dpf.json',
    'gradient': 'derived/gradient-results.json', 'stream': 'derived/streamline-results.json',
}


def frame(prior: Path) -> Path:
    if str(PKG_SRC) not in sys.path:
        sys.path.insert(0, str(PKG_SRC))
    from omp_platform.checks.gate_table import default_contract, required_gates
    from omp_platform.checks.init_run import init_run

    prior = prior.resolve()
    last = load(prior / 'run.json')
    pressure = load(prior / 'derived/pressure-comparison.json')
    geometry = load(prior / 'derived/real-geometry.json')
    inputs = baseline_inputs()
    by_role = {row['role']: row for row in inputs}
    if pressure['verdict'] != 'CONSISTENT' or not geometry['plane']['qualified'] or geometry['units']['length'] != 'm':
        raise ValueError('need the prior same-scope pressure and coordinate checks, not an unqualified inference of metres')
    if {row['role']: (row['sha256'], row['size']) for row in last['inputs']} != {
        role: (rec['sha256'], rec['size']) for role, rec in by_role.items()
    }:
        raise ValueError('prior pressure evidence refers to a different input pair')
    case, data = (by_role[role]['path'] for role in ('case', 'data'))
    cff = cff_metadata(case, data)
    zone = pressure['definition']['zone']
    if (cff['cell_zones'] != [zone] or cff['sets'] != ['1'] or cff['phases'] != ['phase-1']
            or not cff['steady'] or set(VELOCITY).difference(cff['cell_fields'])):
        raise ValueError('frozen single-zone steady three-component velocity scope was not established')
    run = PROJECT / 'runs' / ('cff-velocity-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    run.mkdir()
    seen = host(run)
    init_run(run, mode='post-only', decision='Qualify stack native cell velocity and scoped offline streamlines, curl and Q',
             deliverables=['native/DPF component evidence', 'analytic and real operator evidence', 'figures and gate ledger'])
    record = load(run / 'run.json')
    record['inputs'] = inputs
    record['authorization']['exit_permission'] = True  # owned child readers only; no Fluent exists
    record['authorization']['forbidden'] = ['start Fluent', 'change physics or mesh', 'modify or overwrite any input']
    record['physics'] = {'time': 'steady', 'models': [], 'phases': ['phase-1']}
    record['premises'].update(resource=True, compatibility=False, conserved_transport=True,
                             near_wall_dependence=None, numerical_claim=True, transient_quantitative=False,
                             statistic=False, figures=True)
    schema = default_contract()
    active = required_gates('post-only', record['premises'], schema)
    record['gates_declared'] = [name for name in schema.dependency_order if name in active]
    record['limits'].update(abort=[{'metric': key, 'threshold': threshold, 'units': 'bytes remaining',
                                   'action': 'deny launch or terminate owned worker tree; retain receipts'}
                                  for key, threshold in (('memory', int(1.5 * GiB)), ('commit', 4 * GiB), ('disk', 8 * GiB))],
                            worker_timeout_s=240, render_timeout_s=90, readers_concurrent=1,
                            host_before=seen, basis='prior 2.46 GiB measured worker peak; protect 1.5 GiB RAM, 4 GiB commit, 8 GiB disk')
    record['environment']['host'].update(os=sys.platform, cpu_count=os.cpu_count(), ram_total_bytes=psutil.virtual_memory().total,
                                        commit_limit_bytes=seen['total_commit_bytes'], free_disk_bytes=seen['disk_free_bytes'])
    record['environment']['client'].update(name='offline post-processing', version=sys.version.split()[0])
    record['environment']['compatibility'].update(runtime_line='host-vtk-cff / raw HDF5 / DPF InProcessServer',
                                                    official_support='not assessed; no live solver-client qualification',
                                                    mutations_allowed=False)
    record['velocity_contract'] = {
        'prior_pressure_run': str(prior),
        'scope': {'zone_id': zone['id'], 'zone_name': zone['name'], 'cell_id_first': zone['first'],
                  'cell_id_last': zone['last'], 'set_id': 1, 'phase': 'phase-1',
                  'velocity_units': 'm/s', 'length_units': 'm'},
        'xyz_mapping': dict(zip('xyz', VELOCITY, strict=True)),
        'velocity_tolerance': {'atol_m_s': 2e-6, 'rtol': 2e-7, 'near_zero_m_s': 2e-6, 'coordinates_atol_m': 5e-5,
                               'basis': 'source float64; allowance for reader precision near zero and a few binary32 ULPs, not a physical tolerance. Coordinates: 3 ULPs near 170 m.'},
        'references': {'velocity': 'direct CFF dataset section by unique native cell ID and DPF vector metadata/values; no sorting by magnitude',
                        'gradient': 'independent numerical solve of the frozen native face-neighbor stencil (not a Fluent gradient)',
                        'streamline': 'analytic uniform flow and real nodal incident-cell arithmetic check; real tangent agreement is with this interpolant only'},
        'gradient': {'origin_m': [0, 30, 0], 'normal': [0, 1, 0], 'stencil_condition_max': 1000,
                     'tensor_atol_s_1': 5e-8, 'curl_atol_s_1': 1e-7, 'q_atol_s_2': 1e-7, 'rtol': 2e-7,
                     'geometry_atol_m': 5e-5, 'analytic_atol': 1e-8,
                     'basis': 'binary64 solver agreement on same rank-3 stencil; condition cap limits amplification; no tolerance for omitted boundary conditions'},
        'streamline': {'seeds_m': [[0,30,0], [1.5,30,0], [-1.5,30,0], [0,30,1.5], [0,30,-1.5]],
                       'direction': 'forward', 'integrator_type': 45, 'max_length_m': 45.0, 'initial_step_m': 0.10,
                       'min_step_m': 0.025, 'max_step_m': 0.25, 'max_steps': 4000, 'max_error': 1e-6,
                       'terminal_speed_m_s': 1e-3, 'seed_atol_m': 5e-5, 'min_tangent_cos': 0.98,
                       'node_atol_m_s': 2e-6, 'node_rtol': 2e-7,
                       'basis': 'core seeds at y=30 m precede the downstream limit; metre RK45 steps resolve local curvature; tangent agreement permits up to acos(0.98) with the reconstructed local velocity'},
    }
    save(run / 'raw/cff-metadata.json', cff)
    save(run / 'derived/baseline.json', {'scope': record['velocity_contract']['scope'], 'coordinates_prior': geometry['direct_cff_bounds_m'],
                                        'zones': {'cell': cff['cell_zones'], 'face': cff['face_zones']}, 'fields': cff['cell_fields'],
                                        'prior_baseline': str(prior / 'derived/baseline.json'),
                                        'unmeasured': ['solver model audit', 'historical conservation, wall resolution, convergence']})
    gates = {row['name']: row for row in load(run / 'gates.json')['gates']}
    for name in record['gates_declared']:
        premise = schema.gates[name].premise_id
        gates[name].update(premise='always' if premise == 'always' else f'{premise}={record["premises"][premise]}')
    save(run / 'gates.json', {'contract_revision': 2, 'gates': [gates[name] for name in record['gates_declared']]}, update=True)
    save(run / 'run.json', record, update=True)
    save(run / 'resource_status.json', {'observed_utc': now(), 'operation': 'serial offline velocity workers', 'layer': 'post',
         'host': {'ram_total_bytes': psutil.virtual_memory().total, 'ram_available_bytes': seen['available_memory_bytes'],
                  'commit_used_bytes': seen['total_commit_bytes'] - seen['available_commit_bytes'],
                  'commit_limit_bytes': seen['total_commit_bytes'], 'free_disk_bytes': seen['disk_free_bytes']},
         'processes': [], 'licenses': [], 'workers': [], 'failure': None,
         'probe': {'action': 'sample each owned process tree', 'result': 'UNKNOWN', 'peak_rss_bytes': None}, 'decision': 'continue'})
    event(run, 'frame', 'Freeze component tolerance, native-cell stencil, analytic cases, core seeds, reader headroom and one-worker limit')
    print(run, flush=True)
    return run


def command(run: Path, stage: str, argv: list[str], seconds: int) -> bool:
    resource_path = run / 'resource_status.json'
    resource = load(resource_path)
    receipt = bounded_worker(run, stage, argv, seconds=seconds)
    resource['workers'].append({'name': stage, **receipt})
    ok = receipt['returncode'] == 0 and not receipt['stop_reason'] and not receipt['surviving_pids']
    peak = max((item['peak_worker_tree_rss_bytes'] or 0 for item in resource['workers']), default=0)
    resource['probe'].update(peak_rss_bytes=peak or None, result='PASS' if ok and not resource['failure'] else 'FAIL')
    if not ok:
        resource['failure'] = {'operation': stage, 'stop_reason': receipt['stop_reason'], 'returncode': receipt['returncode'],
                               'stderr': receipt['stderr'], 'process_record': f'raw/{stage}.process.json'}
        if receipt['surviving_pids']:
            resource['decision'] = 'block'
    save(resource_path, resource, update=True)
    event(run, 'execute', f'{stage}: ' + ('completed within limits' if ok else f'read raw/{stage}.process.json'),
          status='success' if ok else 'failed')
    return bool(ok)


def field_status(run: Path, role: str) -> bool:
    payload = run / EVIDENCE[role]
    return payload.is_file() and load(payload).get('qualified') is True


def verify_sources(run: Path) -> bool:
    record = load(run / 'run.json')
    seconds = record['limits']['worker_timeout_s']
    if not command(run, 'native', [sys.executable, '-u', str(SOURCE), 'native', str(run)], seconds):
        return False
    if not field_status(run, 'native'):
        return False
    record['adapters'] = [adapter('vtk-cff', 'host-vtk-cff with direct HDF5 cross-check', list(VELOCITY), EVIDENCE['native'])]
    save(run / 'run.json', record, update=True)
    if not command(run, 'dpf', [str(DPF_PYTHON), '-u', str(SOURCE), 'dpf', str(run)], seconds) or not field_status(run, 'dpf'):
        return False
    dpf_evidence = load(run / EVIDENCE['dpf'])
    dpf_adapter = adapter('dpf', 'DPF v242 InProcessServer',
                          dpf_evidence['metadata']['available_results'], EVIDENCE['dpf'])
    dpf_adapter['server_version'] = dpf_evidence['server']['version']
    record['adapters'].append(dpf_adapter)
    record['status'] = 'baselined'
    record['environment']['compatibility'].update(verdict='offline native velocity scope exercised',
        runtime_compatibility='checked three native cell components by cell ID and source coordinates')
    save(run / 'run.json', record, update=True)
    event(run, 'baseline', 'Three Cartesian components by native cell ID and coordinate scale established before operators')
    return True


def calculate(run: Path, kind: str) -> None:
    if kind == 'gradient':
        from cff_velocity_gradient import analytic_checks, execute
    else:
        from cff_velocity_streamlines import analytic_checks, execute
    from cff_velocity_source import read_volume

    checks = analytic_checks()
    save(run / f'derived/analytic-{kind}.json', checks)
    if not checks.get('qualified'):
        raise RuntimeError(f'{kind} analytic acceptance failed; real operation withheld')
    mesh, _ = read_volume(run)
    execute(run, mesh)


def stream_revision(run: Path) -> bool:
    record = load(run / 'run.json')
    original = load(run / EVIDENCE['stream'])
    traces = original.get('streamlines', {})
    lines = traces.get('lines', [])
    if (original.get('qualified') or not traces.get('all_candidate_seeds_covered')
            or not (original.get('field', {}).get('node_check') or {}).get('qualified')
            or not lines
            or any({key for key, check in row['checks'].items() if not check} - {'termination', 'length_cap'} for row in lines)
            or not all(field_status(run, role) for role in ('native', 'dpf'))
            or baseline_inputs() != record['inputs']):
        raise ValueError('no eligible same-input VTK propagation-endpoint recovery')
    work = run / 'stream-r1'
    work.mkdir(exist_ok=False)
    (work / 'derived').mkdir()
    parameters = record['velocity_contract']['streamline']
    parameters['vtk_buffer_m'] = 5.0
    record['stream_revision'] = {
        'source_parent_run': str(run), 'original_result': '../derived/streamline-results.json',
        'decision': 'VTK 9.5.2 uses proposed/adapted Interval for propagation and can reject a final remainder below minimum step. Integrate through a 5 m buffer and take only complete finite 45 m geometric prefixes.',
        'sources': ['https://github.com/Kitware/VTK/blob/v9.5.2/Filters/FlowPaths/vtkStreamTracer.cxx',
                    'https://github.com/Kitware/VTK/blob/v9.5.2/Common/Math/vtkRungeKutta45.cxx'],
        'preserved': 'seeds, field, interpolant, direction, integration controls, 45 m output cap and original acceptance tolerances',
    }
    record.update(run_id=work.name, created_utc=now(), status='framed')
    save(work / 'run.json', record)
    event(run, 'recovery', 'Freeze stream-r1: VTK propagation budget 50 m, strict emitted 45 m prefix; retain raw trace and original failure')
    ok = command(run, 'stream-r1', [sys.executable, '-u', str(SCRIPT), '--run', str(work), '--worker', 'stream'],
                 record['limits']['worker_timeout_s'])
    if not ok or not field_status(work, 'stream'):
        return False
    return command(run, 'render-stream-r1', [sys.executable, '-u', str(WORKER), 'render',
                   '--manifest', str(work / 'extract-stream/manifest.json'), '--out', str(work / 'figures')],
                   record['limits']['render_timeout_s'])


def operators(run: Path) -> bool:
    if not all(field_status(run, role) for role in ('native', 'dpf')):
        raise ValueError('real operators require both full velocity mappings; no unqualified execution')
    record = load(run / 'run.json')
    if baseline_inputs() != record['inputs']:
        raise ValueError('input fingerprints changed after source qualification')
    success = True
    for kind in ('gradient', 'stream'):
        ok = command(run, kind, [sys.executable, '-u', str(SCRIPT), '--run', str(run), '--worker', kind], record['limits']['worker_timeout_s'])
        qualified = ok and field_status(run, kind)
        if kind == 'stream' and ok and not qualified and (run / EVIDENCE['stream']).is_file():
            qualified = stream_revision(run)
        success &= qualified
        manifest = run / f'extract-{kind}/manifest.json'
        if manifest.is_file():
            success &= command(run, f'render-{kind}', [sys.executable, '-u', str(WORKER), 'render', '--manifest', str(manifest),
                                 '--out', str(run / 'figures' / kind)], record['limits']['render_timeout_s'])
        if load(run / 'resource_status.json')['decision'] == 'block':
            break
    return success


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pressure-run', type=Path, help='earlier same-pair pressure/coordinate evidence')
    parser.add_argument('--run', type=Path, help='existing uniquely framed run; stages do not overwrite raw receipts')
    parser.add_argument('--stage', choices=('all', 'frame', 'sources', 'operators', 'stream-revision'), default='all')
    parser.add_argument('--worker', choices=('gradient', 'stream'), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        if not args.run:
            parser.error('--worker requires --run')
        calculate(args.run.resolve(), args.worker)
        return 0
    if args.run is None and args.pressure_run is None:
        parser.error('--pressure-run is required to frame a new run')
    if args.stage == 'frame' and args.run:
        parser.error('refusing to frame an existing run')
    run = args.run.resolve() if args.run else frame(args.pressure_run)
    if args.stage == 'frame':
        return 0
    if args.stage == 'stream-revision':
        return 0 if stream_revision(run) else 2
    if args.stage in ('all', 'sources') and not verify_sources(run):
        print(f'Velocity scope not qualified; see {run / "raw"}', file=sys.stderr)
        return 2
    if args.stage in ('all', 'operators') and not operators(run):
        print(f'One or more derived capabilities not qualified; see {run / "derived"}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
