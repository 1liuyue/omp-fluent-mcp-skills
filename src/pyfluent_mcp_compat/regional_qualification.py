"""Host-local regional evidence. An index is a list of replay targets, never proof by itself."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path
import sqlite3

import h5py

from omp_platform.jobs.supervision import workstation_slot
from omp_platform.meshing import evaluate_mesh_quality
from omp_platform.post.regional_reference import assess_inputs, benchmark_inputs
from omp_platform.project import ProjectError
from omp_platform.security import atomic_write_json, resolve_confined_path
from omp_platform.store import RunStoreError, sha256_file
from omp_platform.tx import compute_preview_sha256
from omp_platform.tx.case_spec_ir import is_finite_number
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .profile import _profile_inspection


_COMPLETE = MECHANICAL_MAX_VERDICT.value
_BINDING = ('profile_sha256', 'build_id', 'pyfluent_version')
_INDEX = 'regional-evidence.json'


def _host(lock):
    check, _ = _profile_inspection(lock, lock.with_name('expected-tools.json'))
    reason = check['operation_evidence']['reason']
    if check['verdict'] != _COMPLETE or reason not in ('binding_matched', 'operation_evidence_missing'):
        raise ValueError('regional_host_unverified:' + reason)
    return {k: check[k] for k in _BINDING}


def thermal_scope(spec, topology):
    """Describe the observed feature set, without inferring support for arbitrary combinations."""
    regions = spec['regions']
    kinds = Counter(r['kind'] for r in regions.values())
    pairs = defaultdict(list)
    for key, contact in spec['interfaces'].items():
        a, b = sorted((contact['region_a'], contact['region_b']))
        if contact.get('kind', 'thermal-contact') == 'fluid-continuity':
            mode = 'continuity'
        else:
            mode = 'resistive' if (contact.get('contact_resistance_m2_k_w') or 0) > 0 else 'ideal'
        pairs[a, b].append(spec['interface_bindings'][key]['connection'] + ':' + mode)
    contacts = sorted([sorted([regions[a]['kind'], regions[b]['kind']]), sorted(modes)]
                      for (a, b), modes in pairs.items())
    sources = defaultdict(list)
    for src in spec['sources'].values():
        q = src['power_density_w_m3']
        sources[src['region']].append('heat' if q > 0 else 'sink' if q < 0 else 'zero')
    if 'udf' in spec:
        for role in spec['udf']['energy_regions']:
            sources[role].append('udf:energy')
        for role in spec['udf']['drag_kg_m3_s']:
            sources[role].append('udf:linear-drag')
    ports = defaultdict(list)
    for bc in spec['boundaries'].values():
        kind = bc['kind']
        if kind == 'wall':
            kind = next((k for k in ('temperature_k', 'heat_flux_w_m2', 'ambient_temperature_k') if k in bc), 'wall')
            if kind == 'heat_flux_w_m2' and not bc[kind]:
                kind = 'adiabatic'
        ports[bc['region']].append(kind)
    layout = sorted([r['kind'], sorted(ports[key]), sorted(sources[key])] for key, r in regions.items())
    scope = dict(dimension=spec['source']['dimension'], mode='solver', execution=spec['execution'],
                 topology=topology, mesh_profile=spec.get('mesh_profile'), solver=spec['physics']['solver'],
                 turbulence=spec['physics'].get('turbulence'), fluid_regions=kinds['fluid'], solid_regions=kinds['solid'],
                 interfaces=len(spec['interfaces']), contacts=contacts, energy_sources=len(spec['sources']),
                 region_features=layout, initialization=spec['solution']['initialization'])
    if spec['source']['dimension'] == 2:
        scale = spec['source'].get('integral_scale', 1.)
        if scale != 1.0 or spec['source'].get('reference_depth_m', 1.) != 1.0:
            scope['planar_depth_scale'] = 'non-unit-depth'
    features = []
    for stage in spec['solution']['stages']:
        item = []
        if stage.get('equations'):
            item.append('equations:' + ','.join(f'{k}={int(v)}' for k, v in sorted(stage['equations'].items())))
        if stage.get('discretization'):
            item.append('discretization:' + ','.join(f'{k}={v}' for k, v in sorted(stage['discretization'].items())))
        if stage.get('relaxation'):
            item.append('relaxation:' + ','.join(f'{k}={v:g}' for k, v in sorted(stage['relaxation'].items())))
        if item:
            features.append(';'.join(item))
    if features:
        scope['stage_control'] = features
    if 'engineering' in spec:
        scope['engineering_derived'] = sorted(spec['engineering']['derived'])
        scope['engineering_pumps'] = bool(spec['engineering'].get('pumps'))
    if 'closed_section_abs_tol_kg_s' in spec['tolerances']:
        scope['closed_loop_sections'] = len(spec.get('closed_sections', []))
    if any(bc.get('wall_velocity_m_s') and any(bc['wall_velocity_m_s']) for bc in spec['boundaries'].values()):
        scope['wall_driven_flow'] = True
    if any(src.get('force_density_n_m3') or src.get('kind') == 'momentum' for src in spec['sources'].values()):
        scope['native_momentum_sources'] = True
    prop_laws = sorted({
        val['model']
        for mat in spec.get('materials', {}).values()
        for val in mat.values()
        if isinstance(val, dict) and isinstance(val.get('model'), str)
    })
    if prop_laws:
        scope['property_laws'] = prop_laws
    if spec.get('physics', {}).get('gravity_m_s2') is not None:
        scope['gravity'] = True
    porous_count = sum(1 for r in regions.values() if r.get('porous') is not None)
    if porous_count:
        scope['native_porous_regions'] = porous_count
    rotating = sum(1 for r in regions.values() if r.get('mrf') is not None)
    if rotating:
        scope['native_mrf_regions'] = rotating
    if spec.get('named_expressions'):
        scope['named_expressions'] = sorted(spec['named_expressions'])
    physics = spec.get('physics') or {}
    if physics.get('time_mode') == 'transient' or any(
        st.get('time_mode') == 'transient' for st in (spec.get('solution') or {}).get('stages', ())
    ):
        scope['time_mode'] = 'transient'
    if physics.get('compressible'):
        scope['compressible'] = True
    if physics.get('viscous_heating'):
        scope['viscous_heating'] = True
    if physics.get('two_dim_space') == 'axisymmetric':
        scope['two_dim_space'] = 'axisymmetric'
    if physics.get('enhanced_wall'):
        scope['enhanced_wall'] = True
    if physics.get('reactions') not in (None, 'off'):
        scope['reactions'] = physics['reactions']
    if any(m.get('species') for m in spec.get('materials', {}).values()):
        scope['species'] = True
    if any(m.get('viscosity_law') == 'sutherland' for m in spec.get('materials', {}).values()):
        scope['viscosity_sutherland'] = True
    return scope


def _mesh_evidence(store, spec, receipt, setup_tx):
    methods = receipt['methods']
    if (not all(methods.get(k) is True for k in ('regional_topology_verified', 'regional_settings_verified',
                                                'regional_case_reloaded')) or not receipt.get('setup_verified')
            or methods['settings_audit'][-1]['phase'] != 'final_reload'
            or not methods['settings_audit'][-1]['observed_setup']):
        raise ValueError('incomplete_regional_reload')
    native = methods['native_check']
    if not all(is_finite_number(native.get(k)) and native[k] > 0 for k in ('minimum_volume','minimum_face_area')):
        raise ValueError('missing_native_mesh_check')
    root = store.run_dir
    setup = root/'setup/physics'/setup_tx
    if sha256_file(resolve_confined_path(setup/'configured.cas.h5', [root], must_exist=True)) != methods['configured_case_sha256']:
        raise ValueError('configured_case_changed')
    if profile := spec.get('mesh_profile'):
        quality = methods['regional_mesh_quality']
        for name, key in [('native-quality.trn', 'native_report_sha256'), ('ranges.json', 'native_ranges_sha256')]:
            if sha256_file(resolve_confined_path(setup/name, [root], must_exist=True)) != quality[key]:
                raise ValueError('native_quality_changed:' + name)
        gate = evaluate_mesh_quality(quality['metrics'], profile=profile)
        if (quality['metrics']['min_cell_volume'] != native['minimum_volume'] or gate != quality['gate']
                or gate['overall_verdict'] != _COMPLETE):
            raise ValueError('regional_quality_gate_failed')
    with h5py.File(root/'solve/final/final.cas.h5', 'r') as case:
        mesh = case['meshes/1']
        codes = set(map(int, mesh['cells/zoneTopology/cellType'][:]))
        if 0 in codes:
            codes.remove(0)
            for shard in mesh['cells/ctype'].values():
                codes.update(map(int, shard['cell-types'][:]))
    names = {2: 'tet', 3: 'quad', 4: 'hex', 5: 'pyramid', 6: 'prism', 7: 'poly', 1: 'tri'}
    if not codes or codes - names.keys():
        raise ValueError('unknown_regional_cell_type')
    return sorted(names[n] for n in codes)


def _replay(run, host, *, claims=None):
    store, spec, ref = benchmark_inputs(run)
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity['ok'] or integrity['spec'] != spec:
        raise ValueError('regional_snapshot_changed')
    job = store.get_kv('solve_job')
    if not job or job['state'] != 'completed' or not store.qualification_method(job):
        raise ValueError('completed_independently_approved_job_required')
    run_id = store.get_run_meta(flush_projections=False)['run_id']
    txs = [t for t in store.list_transactions() if t['status'] == 'committed' and t['layer'] == 'solve']
    if len(txs) < 2 or json.loads(txs[0]['request_json']).get('operation') != 'setup':
        raise ValueError('missing_committed_regional_setup')
    tx = txs[-1]
    request = json.loads(tx['request_json'])
    context = request['context']
    capabilities = context['capabilities']
    if (any(capabilities.get(k) != v for k, v in host.items()) or capabilities['mode'] != 'solver'
            or capabilities['dimension'] != spec['source']['dimension'] or capabilities['product_version'] != '24.2.0'):
        raise ValueError('regional_host_changed')
    binding = dict(request, layer='solve', run_id=run_id, spec_sha256=integrity['spec_sha256'],
                   snapshot_sha256=integrity['snapshot_file_sha256'], backend='pyfluent-' + capabilities['product_version'])
    if (run_id != run.name or tx['tx_id'] != job['detail'] or tx['idempotency_key'] != job['job_id']
            or tx['preview_sha256'] != job['preview_sha256'] or compute_preview_sha256(binding) != tx['preview_sha256']
            or request['patch'] != {'solve_spec': True} or context.get('regional_setup') is not True
            or not {'load_mesh','regional_setup','solve_stage','save_verify'} <= {op['op_type'] for op in request['compiled_ops']}):
        raise ValueError('regional_job_binding_mismatch')
    result = assess_inputs(store, spec, ref)
    if result['verdict'] != _COMPLETE:
        failed = [k for k, v in result.get('checks', {}).items() if not v['ok']]
        return dict(run_id=run_id, verdict=result['verdict'], reason=result.get('reason', 'independent_reference_failed'),
                    failed_checks=failed)
    if any(pair['jump_limit_source'] != 'frozen' for pair in result['interfaces'].values()):
        raise ValueError('unfrozen_contact_tolerance')
    source = result['source']
    path = run/'solve/final/reload-receipt.json'
    if source['tx_id'] != tx['tx_id'] or source['receipt_sha256'] != sha256_file(path):
        raise ValueError('regional_receipt_changed')
    receipt = json.loads(path.read_bytes())
    topology = _mesh_evidence(store, spec, receipt, txs[0]['tx_id'])
    from .operation_qualification import region_model_checks
    observed = receipt['methods']['settings_audit'][-1]['observed_setup']
    if not all(region_model_checks(spec, observed).values()):
        raise ValueError('incomplete_regional_model_readback')
    if ref.get('stream_basis') == 'uniform-cartesian-inlet-conduction' and topology != ['hex']:
        raise ValueError('incompatible_inlet_reference_mesh')
    if claims is not None:
        from .operation_qualification import _keys
        from omp_platform.post.solve_evidence import evidence_check
        claims.extend(_keys(spec, receipt, evidence_check(store, spec)))
    scope = thermal_scope(spec, topology)
    if ref.get('closed_loop_basis'):
        scope['reference_basis'] = 'closed_loop_sections'
    elif ref['streams']:
        scope['reference_basis'] = ref.get('stream_basis', 'advection')
    else:
        scope['reference_basis'] = 'ordered_heat_rates' if ref['ordered_duty'] else 'specified_heat_rates'
    return dict(verdict=_COMPLETE, run_id=run_id, tx_id=tx['tx_id'], tested_utc=source['recorded_utc'],
                signature=compute_preview_sha256(scope), scope=scope, checks=len(result['checks']),
                receipt_sha256=source['receipt_sha256'], snapshot_sha256=integrity['snapshot_file_sha256'],
                source_sha256=spec['source']['sha256'], cas_sha256=receipt['cas_sha256'], dat_sha256=receipt['dat_sha256'])


def _index(lock, host):
    path = lock.with_name(_INDEX)
    if not path.exists():
        return []
    index = json.loads(path.read_bytes())
    if not isinstance(index, dict) or index.get('schema_version') != 1 or not isinstance(index.get('runs'), list):
        raise ValueError('invalid_regional_index')
    if index.get('host') != host:
        raise ValueError('regional_index_host_changed')
    ids = set()
    for entry in index['runs']:
        if (not isinstance(entry, dict) or not isinstance(entry.get('run_id'), str) or entry['run_id'] in ids
                or not isinstance(entry.get('path'), str) or not Path(entry['path']).is_absolute()
                or Path(entry['path']).name != entry['run_id'] or not isinstance(entry.get('digest'), str)
                or type(entry.get('dimension')) is not int or entry['dimension'] not in (2, 3)):
            raise ValueError('invalid_regional_index_entry')
        ids.add(entry['run_id'])
    return index['runs']


def regression(lock, runs=(), *, publish=False, dimension=None, allowed_roots=None):
    """Replay every requested Run. Index publication is all-or-nothing and never edits a Run."""
    lock = Path(lock).resolve()
    try:
        host = _host(lock)
        entries = _index(lock, host)
    except (OSError, ValueError) as exc:
        return dict(verdict=Verdict.BLOCKED.value, reason=str(exc), results=[])
    indexed = {entry['run_id']: entry for entry in entries}
    targets = list(map(Path, runs)) if runs else [Path(e['path']) for e in entries
                                                 if dimension is None or e['dimension'] == dimension]
    if not targets:
        return dict(verdict=Verdict.UNKNOWN.value, reason='regional_evidence_missing', results=[])
    results, updates = [], {}
    for target in targets:
        try:
            if allowed_roots is not None:
                resolve_confined_path(target.parent.parent, allowed_roots, must_exist=True)
                resolve_confined_path(target, allowed_roots, must_exist=True)
            run = target.resolve(strict=True)
            if run.parent.name != 'runs' or run.name in updates:
                raise ValueError('expected_distinct_project_runs')
            original = indexed.get(run.name)
            if not runs and not original:
                raise ValueError('regional_index_path_changed')
            if original and Path(original['path']) != run:
                raise ValueError('duplicate_regional_run_id')
            claims = []
            row = _replay(run, host, claims=claims) if runs and not publish else _replay(run, host)
            if row['verdict'] == _COMPLETE:
                entry = dict(run_id=run.name, path=str(run), dimension=row['scope']['dimension'],
                             digest=compute_preview_sha256(row))
                if original and original != entry:
                    raise ValueError('regional_evidence_drift')
                updates[run.name] = entry
                if claims:
                    row = dict(row, operations=claims)
        except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError,
                sqlite3.Error, RunStoreError, ProjectError) as exc:
            row = dict(run_id=target.name, verdict=Verdict.BLOCKED.value, reason=str(exc))
        if dimension is None or row.get('scope', {}).get('dimension', dimension) == dimension:
            results.append(row)
    passed = all(r['verdict'] == _COMPLETE for r in results) and bool(results)
    if publish and passed:
        with workstation_slot():
            if not runs or dimension is not None or _host(lock) != host or _index(lock, host) != entries:
                raise ValueError('regional_publication_requires_unchanged_host_and_explicit_runs')
            indexed.update(updates)
            atomic_write_json(lock.with_name(_INDEX), dict(schema_version=1, host=host,
                                                           runs=[indexed[k] for k in sorted(indexed)]))
    return dict(verdict=_COMPLETE if passed else Verdict.BLOCKED.value if results else Verdict.UNKNOWN.value,
                host=host, published=publish and passed, results=results)


def regional_matrix(lock, *, dimension, mode, backend_status, allowed_roots=None, runs=()):
    if backend_status != 'available' or mode != 'solver':
        return dict(status='unavailable', scopes=[], rejected=[])
    report = regression(lock, runs=runs, dimension=dimension, allowed_roots=allowed_roots)
    scopes, rejected = [], []
    for row in report['results']:
        if row['verdict'] == _COMPLETE:
            scopes.append(dict(state='verified_live', **row))
        else:
            rejected.append(dict(run_id=row['run_id'], verdict=row['verdict']))
    return dict(status=report['verdict'], reason=report.get('reason'), scopes=scopes, rejected=rejected)
