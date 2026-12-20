"""Compare the frozen stack cell static-pressure scope through VTK and DPF, offline."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from comparison_error import comparison_error

ROOT = Path(__file__).resolve().parents[1]
DPF = ROOT / 'packages/omp-fluent-mcp/src/pyfluent_mcp_compat/_workers/dpf_runner.py'
VTK_SOURCE = 'https://github.com/Kitware/VTK/blob/v9.5.2/IO/FLUENTCFF/vtkFLUENTCFFReader.cxx'
MARKER = '@@OMP_MCP_RESULT@@'


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def save(path: Path, data: dict, *, update: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w' if update else 'x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write('\n')


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def file_record(path: Path) -> dict:
    st = path.stat()
    with path.open('rb') as f:
        sha = hashlib.file_digest(f, 'sha256').hexdigest()
    return {'path': str(path), 'size': st.st_size, 'mtime_ns': st.st_mtime_ns,
            'mtime_utc': datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(), 'sha256': sha}


def baseline_inputs(project: Path, pair_id: str | None = None) -> list[dict]:
    allowed_pairs = (pair_id,) if pair_id else ('stack-baseline', 'stack-180w-80pct')
    entries = [
        row for row in load(project / 'project.json')['inputs']
        if row['pair_id'] in allowed_pairs
    ]
    if sorted(row['role'] for row in entries) != ['case', 'data']:
        raise ValueError(f'expected exactly one case and data for pair_id={pair_id or allowed_pairs}')
    result = []
    for row in entries:
        record = file_record((project / row['path']).resolve())
        expected = (row['size_bytes'], row['sha256'], datetime.fromisoformat(row['modified_utc']))
        actual = (record['size'], record['sha256'], datetime.fromisoformat(record['mtime_utc']))
        if not row['read_only'] or actual != expected:
            raise ValueError(f"manifest metadata mismatch: {row['id']}: {actual!r} != {expected!r}")
        result.append({**record, 'role': row['role'], 'id': row['id'], 'pair_id': row['pair_id']})
    return result


def cff_metadata(case: str, data: str) -> dict:
    import h5py

    with h5py.File(case, 'r') as cas, h5py.File(data, 'r') as dat:
        def zones(kind: str) -> list[dict]:
            group = cas[f'meshes/1/{kind}/zoneTopology']
            names = group['name'][0].decode().split(';')
            return [dict(id=int(zid), name=label, first=int(lo), last=int(hi), type=int(typ))
                    for zid, label, lo, hi, typ in zip(group['id'], names, group['minId'], group['maxId'], group['zoneType'], strict=True)]

        sets = sorted(key for key in dat['results'] if key.isdecimal())
        phases = sorted(dat['results/1'])
        pressure = dat['results/1/phase-1/cells/SV_P/1']
        settings = cas['settings/Rampant Variables'][0].decode()
        data_settings = dat['settings/Data Variables'][0].decode()
        fields = sorted(k for k in dat['results/1/phase-1/cells'] if k != 'fields')
        return {
            'origin': {key: f['settings/Origin'][0].decode() for key, f in (('case', cas), ('data', dat))},
            'embedded_case_name': dat['settings/Case File'][0].decode(), 'mesh_id': 1,
            'physical_time_setting': re.search(r'^\(flow-time ([^)]+)\)', data_settings, re.M)[1],
            'steady': '(rp-unsteady? #f)' in settings,
            'operating_pressure_pa': float(re.search(r'^\(operating-pressure ([^)]+)\)', settings, re.M)[1]),
            'cell_zones': zones('cells'), 'face_zones': zones('faces'), 'sets': sets, 'phases': phases,
            'pressure': {'path': pressure.name, 'dtype': str(pressure.dtype), 'shape': list(pressure.shape),
                         'first': int(pressure.attrs['minId'][0]), 'last': int(pressure.attrs['maxId'][0])},
            'cell_fields': fields[:64], 'cell_field_count': len(fields), 'cell_fields_truncated': len(fields) > 64,
            'full_inventory_query': 'HDF5 /results/1/phase-1/cells',
            'h5py': h5py.__version__, 'HDF5': h5py.version.hdf5_version,
        }


def vtk_probe(run: Path, *, metadata_only: bool) -> None:
    import numpy as np
    from vtkmodules.util.numpy_support import vtk_to_numpy
    from vtkmodules.vtkIOFLUENTCFF import vtkFLUENTCFFReader

    start = perf_counter()
    contract = load(run / 'run.json')
    cff = load(run / 'raw/cff-metadata.json')
    paths = {row['role']: row['path'] for row in contract['inputs']}
    if paths['case'].removesuffix('.cas.h5') != paths['data'].removesuffix('.dat.h5'):
        raise ValueError('VTK must discover the exact sibling data file')
    reader = vtkFLUENTCFFReader()
    errors = []
    reader.AddObserver('ErrorEvent', lambda *_: errors.append('vtkFLUENTCFFReader ErrorEvent'))
    reader.SetFileName(paths['case'])
    reader.UpdateInformation()
    arrays = [reader.GetCellArrayName(i) for i in range(reader.GetNumberOfCellArrays())]
    if errors or 'SV_P' not in arrays:
        raise RuntimeError(f'VTK metadata: errors={errors}; raw cell arrays={arrays}')
    reader.DisableAllCellArrays()
    reader.SetCellArrayStatus('SV_P', 1)
    enabled = [name for name in arrays if reader.GetCellArrayStatus(name)]
    if enabled != ['SV_P']:
        raise RuntimeError(f'unexpected reader array selection: {enabled}')
    print(MARKER + json.dumps({'route': 'host-vtk-cff', 'stage': 'metadata', 'metadata_s': perf_counter() - start,
          'available_count': len(arrays), 'available': arrays[:64], 'truncated': len(arrays) > 64,
          'inventory_query': 'vtkFLUENTCFFReader.GetCellArrayName(index)', 'enabled_arrays': enabled,
          'versions': {key: importlib.metadata.version(key) for key in ('vtk', 'numpy')}, 'source': VTK_SOURCE}), flush=True)
    if metadata_only:
        return
    if cff['sets'] != ['1'] or cff['phases'] != ['phase-1'] or len(cff['cell_zones']) != 1:
        raise ValueError('no proven single-set, single-phase, single-volume-block mapping')
    start = perf_counter()
    reader.Update()
    elapsed = perf_counter() - start
    start = perf_counter()
    blocks = reader.GetOutput()
    if errors or blocks.GetNumberOfBlocks() != 1:
        raise RuntimeError(f'expected one volume block; errors={errors}, block count={blocks.GetNumberOfBlocks()}')
    block = blocks.GetBlock(0)
    if not block or not block.IsA('vtkUnstructuredGrid'):
        raise RuntimeError('block 0 is not a VTK volume grid')
    pressure = block.GetCellData().GetArray('SV_P')
    if not pressure or pressure.GetNumberOfComponents() != 1 or pressure.GetNumberOfTuples() != block.GetNumberOfCells():
        raise RuntimeError('one static pressure per volume cell required')
    # Reader RequestData populates one vtkUnstructuredGrid per CellZones entry;
    # a single Fluent cell zone uniquely maps to the only output block.
    values = vtk_to_numpy(pressure)
    finite = values[np.isfinite(values)]
    result = {
        'stage': 'statistics', 'load_s': elapsed, 'block_index': 0, 'zone': cff['cell_zones'][0],
        'mapping': 'only Fluent volume zone -> only reader CellZones block', 'field': 'SV_P', 'location': 'cell',
        'time_set': 1, 'phase': 1, 'count': values.size, 'finite_count': finite.size,
        'non_finite_count': values.size - finite.size, 'bounds': list(block.GetBounds()),
        'bounds_units': 'm (Fluent stored mesh coordinates; DPF result-info SI)',
        'min': float(finite.min()) if finite.size else None, 'max': float(finite.max()) if finite.size else None,
        'mean': float(finite.mean(dtype=np.float64)) if finite.size else None,
        'quantiles': dict(zip(['0.05', '0.5', '0.95'], np.quantile(finite, [.05, .5, .95]).tolist(), strict=True)) if finite.size else None,
    }
    result['extraction_s'] = perf_counter() - start
    print(MARKER + json.dumps(result, allow_nan=False), flush=True)


def receipt(run: Path, name: str) -> dict:
    path = run / 'raw' / f'{name}.stdout'
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    rows = [json.loads(line.removeprefix(MARKER)) for line in lines if line.startswith(MARKER)]
    if name.startswith('vtk'):
        return {row['stage']: row for row in rows}
    return rows[-1] if rows else {}


def compare(mapping: dict, vtk: dict, dpf: dict, operations: list[dict]) -> dict:
    vtk_stats = vtk.get('statistics', {})
    ref = dpf.get('sample', {})
    rows = []
    reason = None
    verdict = 'UNKNOWN'
    if any(op['stop_reason'] or op['returncode'] != 0 or op['surviving_pids'] for op in operations):
        verdict, reason = 'BLOCKED', 'reader launch, load, or cleanup exceeded the frozen worker budget or failed; see process and raw receipts'
    elif not vtk_stats or dpf.get('error') or not dpf.get('cleanup', {}).get('ok'):
        verdict, reason = 'BLOCKED', 'reader extraction or cleanup failed; see raw receipts'
    else:
        zone = mapping['zone']
        dpf_rows = ref.get('zones', [])
        matched = (
            dpf.get('time', {}).get('n_sets') == 1 and dpf['time']['selected_time_set'] == vtk_stats['time_set'] == mapping['time_set']
            and ref.get('operator') == 'result.static_pressure' and ref.get('unit') == 'Pa'
            and ref.get('location', '').lower() in {'elemental', 'cells', 'cell'}
            and ref.get('zone') == {'kind': 'cell', 'zone_id': zone['id'], 'name': zone['name']}
            and len(dpf_rows) == 1 and not ref.get('zones_truncated')
            and dpf_rows[0]['zone_id'] == zone['id'] and dpf_rows[0]['phase'] in {None, 1}
            and dpf_rows[0]['labels'].get('time') in {None, mapping['time_set']}
            and dpf_rows[0]['location'] == ref['location'] and dpf_rows[0]['unit'] == ref['unit']
            and not set(dpf_rows[0]['labels']).difference({'phase', 'zone', 'time'})
        )
        if not matched:
            reason = 'DPF time/field/zone/association/unit or phase cannot be matched without ambiguity'
        elif not (vtk_stats['count'] == ref['count'] == zone['last'] - zone['first'] + 1):
            reason = 'different cell counts; check partitions and reader mapping before comparing numeric reductions'
        elif not (vtk_stats['count'] == vtk_stats['finite_count'] == ref['finite_count']):
            reason = 'non-finite field samples prevent a finite same-scope comparison'
        else:
            verdict = 'CONSISTENT'
            reason = 'all same-scope checks and frozen tolerances met'
    for stat in ('count', 'finite_count', 'non_finite_count', 'min', 'max', 'mean'):
        a = vtk_stats.get(stat)
        b = ref.get(stat)
        if stat == 'non_finite_count' and 'count' in ref and 'finite_count' in ref:
            b = ref['count'] - ref['finite_count']
        row = {'stat': stat, 'vtk': a, 'dpf': b, 'units': 'Pa' if stat in ('min', 'max', 'mean') else 'cells',
               'threshold': mapping['tolerances'].get(stat), 'difference': None, 'verdict': verdict if verdict != 'CONSISTENT' else 'CONSISTENT'}
        if verdict in {'CONSISTENT', 'FAIL'}:
            row['verdict'] = 'CONSISTENT'
            row['difference'] = a - b
            if row['threshold']:
                limits = row['threshold']
                error = comparison_error(a, b, 'Pa', limits['near_zero'])
                allowance = limits['atol'] + (limits['rtol'] * abs(b) if error['relative_error'] is not None else 0)
                row.update(error, allowed_absolute_error=allowance)
                if error['absolute_error'] > allowance:
                    row['verdict'] = verdict = 'FAIL'
                    reason = 'same-scope scalar reductions exceed the frozen tolerance'
        rows.append(row)
    return {'verdict': verdict, 'reason': reason, 'definition': mapping, 'statistics': rows,
            'routes': {'vtk': 'raw/vtk.stdout', 'dpf': 'raw/dpf.stdout'}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, help='Project directory containing project.json')
    parser.add_argument('--pair-id', default=None, help='Optional pair_id to select from project.json inputs')
    parser.add_argument('--worker', type=Path, metavar='RUN')
    parser.add_argument('--metadata-only', action='store_true')
    args = parser.parse_args()
    if args.worker:
        vtk_probe(args.worker, metadata_only=args.metadata_only)
        return
    if args.project is None:
        parser.error('--project is required when not running with --worker')
    project = args.project.expanduser().resolve()

    from postprocess_budget import GiB, bounded_worker, host
    import psutil

    created = now()
    paths = baseline_inputs(project, pair_id=args.pair_id)
    pair = {row['role']: row['path'] for row in paths}
    run = project / 'runs' / ('cff-probe-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    run.mkdir()
    print(run, flush=True)
    observed = host(run)
    dpf_python = ROOT / '.venv-dpf/Scripts/python.exe'
    ansys = os.environ.get('AWP_ROOT242', '').strip().strip('"')
    abort = [{'metric': kind, 'threshold': limit, 'units': 'bytes remaining',
              'action': 'do not start or terminate only the owned worker tree; retain raw receipts'}
             for kind, limit in [('memory', int(1.5 * GiB)), ('commit', 4 * GiB), ('disk', 8 * GiB)]]
    thresholds = {'atol': .001, 'atol_units': 'Pa', 'rtol': 2e-7, 'near_zero': .001, 'near_zero_units': 'Pa',
                  'basis': 'float64 CFF, VTK double; conservatively allow ~2 binary32 relative rounding steps in DPF conversion plus a 1 mPa absolute floor'}
    premises = dict(resource=True, compatibility=False, mesh=False, solver_run=False, iteration_or_time_step=False,
                    conserved_transport=True, near_wall_dependence=None, numerical_claim=True,
                    transient_quantitative=False, statistic=False, discretization_claim=False, multi_run=False, figures=True)
    gates = ['environment', 'inputs', 'baseline_audit', 'resource_capacity', 'conservation', 'wall_resolution',
             'reference_consistency', 'figure_table_integrity', 'delivery']
    contract = {
        'schema_version': 4, 'contract_revision': 2, 'run_id': run.name, 'created_utc': created,
        'mode': 'post-only', 'objective': {'decision': 'Compare frozen stack-baseline cell static pressure; release only evidenced scopes',
        'deliverables': ['double-reader comparison', 'algorithm capability verdicts', 'evidenced readonly diagnostic and figures']},
        'authorization': {'mutations': ['write new derived evidence only'], 'session_ownership': 'owned', 'exit_permission': True,
                          'forbidden': ['launch Fluent', 'solve', 'change or overwrite sources']},
        'physics': {'time': 'steady', 'models': [], 'phases': ['phase-1']},
        'limits': {'abort': abort, 'cores': 1, 'max_iterations': 0, 'max_time_steps': 0, 'checkpoint_every': 0,
                   'one_reader_at_a_time': True, 'metadata_deadline_s': 90, 'reader_deadline_s': 240,
                   'basis': {'measured': observed, 'decision': 'retain 1.5 GiB physical for OS, 4 GiB commit and 8 GiB disk; no concurrent heavy worker'}},
        'candidate_tolerances': {stat: thresholds for stat in ('min', 'max', 'mean')},
        'environment': {'solver': {'product_version': None, 'service_pack': None, 'build_id': None},
                        'client': {'name': 'offline post-processing', 'version': sys.version.split()[0]},
                        'schema_version': None, 'schema_service_pack': None, 'schema_service_pack_source': None,
                        'schema_service_pack_evidence': None, 'session_evidence': None, 'license_evidence': None,
                        'profile': {'id': None, 'fingerprint': None}, 'compatibility': {'verdict': None, 'official_support': None,
                        'runtime_compatibility': None, 'runtime_line': 'VTK/DPF file readers', 'mutations_allowed': False},
                        'host': {'os': sys.platform, 'cpu_count': os.cpu_count(), 'ram_total_bytes': psutil.virtual_memory().total,
                                 'commit_limit_bytes': observed['total_commit_bytes'], 'free_disk_bytes': observed['disk_free_bytes']}},
        'adapters': [], 'references': [], 'metrics': [], 'criteria': [], 'inputs': paths,
        'child_runs': [], 'comparisons': [], 'gates_declared': gates, 'status': 'framed', 'conclusion_level': 'unverified',
    }
    save(run / 'run.json', contract)
    save(run / 'outputs.json', {'contract_revision': 2, 'outputs': [], 'figures': []})
    save(run / 'gates.json', {'contract_revision': 2, 'gates': [dict(name=g, premise='declared post-only gate', criterion_ids=[], verdict='UNKNOWN', reason='Frame, not yet evaluated', observed=None, evidence=[], evaluated_utc=now(), approver=None, approval_method=None, accepted_by=None, consequence=None) for g in gates]})
    event(run, 'frame', 'freeze inputs, resource stops and candidate numerical thresholds')
    (run / 'raw').mkdir()
    resource_path = run / 'resource_status.json'
    resource = {'observed_utc': now(), 'operation': 'offline CFF reader comparison', 'layer': 'post',
                'host': {'ram_total_bytes': psutil.virtual_memory().total, 'ram_available_bytes': observed['available_memory_bytes'],
                         'commit_used_bytes': observed['total_commit_bytes'] - observed['available_commit_bytes'],
                         'commit_limit_bytes': observed['total_commit_bytes'], 'pagefile_bytes': psutil.swap_memory().total,
                         'free_disk_bytes': observed['disk_free_bytes']}, 'processes': [], 'licenses': [], 'workers': [],
                'solver': {'active': False, 'solving': False, 'cells': None, 'precision': None, 'processes': 0},
                'failure': {'type': None, 'message': None, 'log': None}, 'checkpoint': {'case': None, 'data': None, 'verified': False},
                'containment': ['one reader worker at a time', 'only terminate owned workers'], 'changed_resources': [],
                'probe': {'action': 'measure VTK/DPF offline', 'result': 'UNKNOWN', 'peak_rss_bytes': None}, 'decision': 'continue'}
    save(resource_path, resource)

    def execute(name: str, command: list[str], seconds: float, params: dict | None = None) -> dict:
        result = bounded_worker(run, name, command, seconds=seconds, params=params)
        resource['workers'].append({'name': name, **result})
        save(resource_path, resource, update=True)
        return result

    cff = cff_metadata(pair['case'], pair['data'])
    save(run / 'raw/cff-metadata.json', cff)
    cmd = [sys.executable, '-u', str(Path(__file__).resolve()), '--worker', str(run)]
    target = cff['cell_zones'][0]
    params = {'cas': pair['case'], 'dat': pair['data'], 'ansys_path': ansys,
              'surface': target['name'], 'field': 'static_pressure', 'quantity': 'field-stats', 'out_dir': None}
    dpf_cmd = [str(dpf_python), '-u', str(DPF)]
    metadata_vtk = execute('vtk-metadata', [*cmd, '--metadata-only'], contract['limits']['metadata_deadline_s'])
    metadata_dpf = execute('dpf-metadata', dpf_cmd, contract['limits']['metadata_deadline_s'], {**params, 'metadata_only': True})
    vtk_inventory, dpf_inventory = receipt(run, 'vtk-metadata'), receipt(run, 'dpf-metadata')
    mapping = {'zone': target, 'field': {'vtk': 'SV_P', 'dpf': 'result.static_pressure', 'quantity': 'gauge static pressure'},
               'units': 'Pa', 'pressure_basis': 'saved Fluent SV_P is static gauge pressure; operating pressure recorded but not added',
               'time_set': 1, 'phase': 'phase-1', 'location': 'cell', 'weight': 'one per finite Fluent cell, not volume-weighted',
               'tolerances': contract['candidate_tolerances'], 'source': 'raw/cff-metadata.json',
               'required_count': target['last'] - target['first'] + 1}
    reasons = []
    if not (cff['steady'] and cff['sets'] == ['1'] and cff['phases'] == ['phase-1'] and len(cff['cell_zones']) == 1
            and target['type'] == 1 and cff['pressure']['dtype'] == 'float64'
            and cff['pressure']['first'] == target['first'] and cff['pressure']['last'] == target['last']):
        reasons.append('CFF single steady volume/phase/section not established')
    if not vtk_inventory.get('metadata'):
        reasons.append('VTK pressure metadata not available')
    if not (dpf_inventory.get('time', {}).get('n_sets') == 1
            and dpf_inventory.get('mesh_info', {}).get('cell_zones', {}).get(str(target['id'])) == target['name']
            and 'static_pressure' in dpf_inventory.get('result_info', {}).get('available_results', [])
            and dpf_inventory['result_info']['unit_system_name'].startswith('SI:')):
        reasons.append('DPF corresponding result set, fluid zone, pressure operator or SI metadata not established')
    if vtk_inventory.get('metadata'):
        contract['adapters'].append(adapter('vtk', 'host-vtk-cff', vtk_inventory['metadata']['available'], 'raw/vtk-metadata.stdout'))
    if dpf_inventory.get('result_info', {}).get('available_results'):
        contract['adapters'].append(adapter('dpf', 'DPF v242 InProcessServer', dpf_inventory['result_info']['available_results'], 'raw/dpf-metadata.stdout'))
    mapping['metadata_blockers'] = reasons
    contract['comparison_scope'] = mapping
    save(run / 'derived/field-zone-map.json', mapping)
    save(run / 'run.json', contract, update=True)
    event(run, 'baseline', 'inventory written; comparison scope and tolerances frozen before field statistics', status='partial' if reasons else 'success')
    if reasons:
        verdict = 'BLOCKED' if any(op['returncode'] != 0 or op['stop_reason'] or op['surviving_pids'] for op in (metadata_vtk, metadata_dpf)) or dpf_inventory.get('error') else 'UNKNOWN'
        report = {'verdict': verdict, 'reason': '; '.join(reasons), 'definition': mapping, 'statistics': [],
                  'routes': {'vtk': 'raw/vtk-metadata.stdout', 'dpf': 'raw/dpf-metadata.stdout'}}
    else:
        work_vtk = execute('vtk', cmd, contract['limits']['reader_deadline_s'])
        work_dpf = execute('dpf', dpf_cmd, contract['limits']['reader_deadline_s'], params)
        report = compare(mapping, receipt(run, 'vtk'), receipt(run, 'dpf'), [work_vtk, work_dpf])
    save(run / 'derived/pressure-comparison.json', report)
    unchanged = [{**file_record(Path(row['path'])), 'role': row['role']} for row in paths]
    save(run / 'raw/input-recheck.json', {'after': unchanged, 'unchanged': all(all(old[k] == new[k] for k in ('size', 'mtime_ns', 'sha256')) for old, new in zip(paths, unchanged, strict=True))})
    resource['probe']['peak_rss_bytes'] = max((row['peak_worker_tree_rss_bytes'] or 0 for row in resource['workers']), default=0) or None
    resource['probe']['result'] = 'UNKNOWN' if report['verdict'] == 'BLOCKED' else 'PASS'
    save(resource_path, resource, update=True)
    event(run, 'verify', f"CFF adjudication {report['verdict']}: {report['reason']}", status='success' if report['verdict'] == 'CONSISTENT' else 'partial')
    (run / 'replay.md').write_text('# Replay in a new run\n\nFrom the repository root, using the configured AWP_ROOT242:\n\n```powershell\n.venv/Scripts/python.exe scripts/probe_cff_pressure.py\n```\n\nThe per-worker `raw/*.process.json` records exact argv and stdin artifact. A replay creates a fresh UTC directory, not a replacement of this evidence.\n', encoding='utf-8')
    print(json.dumps(report, indent=2), flush=True)


def adapter(name: str, route: str, inventory: list[str], evidence: str) -> dict:
    return {'id': name, 'capability': 'offline-reader', 'route': route, 'server_id': None, 'server_version': None,
            'inventory_kind': 'offline-reader', 'inventory_utc': now(), 'inventory_names': inventory,
            'inventory_sha256': None, 'probe_evidence': evidence, 'notes': None}


def event(run: Path, phase: str, action: str, *, status: str = 'success') -> None:
    path = run / 'events.jsonl'
    seq = len(path.read_text(encoding='utf-8').splitlines()) + 1 if path.exists() else 1
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(dict(utc=now(), seq=seq, phase=phase, action=action, target=None, mutating=False,
                                before=None, after=None, units=None, reason=None, validation=None, readback=None,
                                checkpoint=None, status=status, retry_of=None), ensure_ascii=False) + '\n')


if __name__ == '__main__':
    main()
