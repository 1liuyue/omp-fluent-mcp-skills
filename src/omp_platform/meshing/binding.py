"""Mesh intent, CAD correspondence and immutable, transaction-owned solver input."""
import json
import math
import re

import numpy as np

from .methods import MESHING_METHODS
from .quality import native_gate, native_mesh_check
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from ..geometry.features import inspect_fluid
from ..security import resolve_confined_path
from ..spec_identity import canonical_digest
from ..store import sha256_file


_MESH_FILES = {
    'volume.cas.h5': 'selected_mesh',
    'selected.json': 'mesh_binding',
    'quality.json': 'mesh_quality',
    'native-quality.trn': 'native_mesh_quality',
    'ranges.json': 'native_mesh_ranges',
    'native-check.trn': 'native_mesh_check',
}
_NATIVE_FILES = {
    'native-quality.trn': 'native_report_sha256',
    'ranges.json': 'native_ranges_sha256',
    'native-check.trn': 'native_check_sha256',
}


def native_quality_readings(text, ranges):
    """Cross-check rounded Fluent transcript readings against full-precision field ranges."""
    metrics = {}
    for label, key in [('Minimum Orthogonal Quality', 'min_orthogonal_quality'),
                       ('Maximum Aspect Ratio', 'max_aspect_ratio')]:
        match = re.search(label + r'\s*=\s*([\d.eE+-]+)', text)
        if not match:
            raise ValueError('missing_native_quality:' + key)
        metrics[key] = float(match[1])
    orthogonal = ranges['orthogonal-quality'][0]
    aspect = ranges['aspect-ratio'][1]
    if (not np.isclose(orthogonal, metrics['min_orthogonal_quality'], rtol=1.e-5)
            or not np.isclose(aspect, metrics['max_aspect_ratio'], rtol=1.e-5)):
        raise ValueError(f'inconsistent_quality_ranges:{ranges}')
    low, high = ranges['cell-equiangle-skew']
    if not 0 <= low <= high <= 1:
        raise ValueError('invalid_native_skewness')
    return dict(min_orthogonal_quality=orthogonal, max_aspect_ratio=aspect, max_skewness=high)


def prior_budget_failure(store, snapshot_sha256, profile_sha256):
    """Only a final-volume overrun in this immutable Run blocks an identical retry."""
    for tx in reversed(store.list_transactions()):
        if tx['layer'] != 'mesh' or tx['status'] != 'rolled_back' or tx.get('resolution') or not tx['error_json']:
            continue
        error = json.loads(tx['error_json'])
        if error.get('stage') != 'mesh' or error.get('detail') != 'cell_budget_exceeded':
            continue
        request = json.loads(tx['request_json'])
        if (request.get('snapshot_sha256') != snapshot_sha256
                or request.get('context', {}).get('host', {}).get('profile_sha256') != profile_sha256
                or request.get('patch') != {'build_mesh': True}):
            continue
        params = request['compiled_ops'][0]['params']
        recipe = params['recipe']
        result = dict(check='mesh_cell_budget', verdict=Verdict.BLOCKED.value, reason='cell_budget_exceeded',
                      tx_id=tx['tx_id'], max_cells=recipe['max_cells'], method=recipe['method'],
                      final_cell_count=error.get('final_cell_count'))
        if 'cad' in params:
            result.update(volume_m3=params['cad']['volume_m3'], max_size_m=recipe['max_size_m'])
        return result
    return None


def sizing_advice(cad, recipe, kinds):
    """Equivalent uniform cubes and triangular wall prisms, not converted solver cells."""
    h = recipe['max_size_m']
    volume = cad['volume_m3']
    result = dict(status='advisory', volume_m3=volume, max_size_m=h, max_cells=recipe['max_cells'],
                  uniform_cube_count=math.ceil(volume / h**3),
                  equivalent_cube_size_at_budget_m=math.cbrt(volume / recipe['max_cells']),
                  final_cell_count=None)
    if recipe['method'] == 'gmsh-hxt-bl-poly':
        wall = math.fsum(f['area_m2'] for role, faces in cad['roles'].items() if kinds[role] == 'wall' for f in faces)
        result['wall_prism_estimate'] = math.ceil(4 * wall / (math.sqrt(3) * h**2)) * recipe['layers']
    return result


def cad_selectors(recipe):
    return {f'{role}:{i}': rule for role,rules in recipe['selectors'].items() for i,rule in enumerate(rules)}


def cad_binding(path, spec, executable):
    result = inspect_fluid(path, executable, cad_selectors(spec['mesh_intent']['recipe']))
    return bind_step_features(result, spec)


def prepared_cad(store, anchor):
    evidence = store.get_kv('task_cad_binding')
    if not evidence:
        raise ValueError('cad_preparation_required: mesh-build RUN --prepare-cad')
    if (evidence['snapshot_sha256'] != anchor['snapshot_file_sha256']
            or evidence['source_sha256'] != anchor['spec']['source']['sha256']
            or evidence['cad_sha256'] != canonical_digest(evidence['cad'])):
        raise ValueError('cad_binding_changed')
    return evidence['cad']


def bind_step_features(result, spec):
    """Build the same CAD groups and layer clearances for live and replayed features."""
    recipe = spec['mesh_intent']['recipe']
    if result['status'] != 'matched':
        raise ValueError(f"{result['status']}:{result.get('reason',result.get('candidates'))}")
    if result['audit']['length_unit'] != spec['source']['coord_unit']:
        raise ValueError('declared_STEP_unit_mismatch')
    if result['audit']['sha256'] != spec['source']['sha256']:
        raise ValueError('mesh_source_changed')
    geo = result['geometry']
    if geo['components'][0]['shells'] != 1:
        raise ValueError('internal_void_requires_review')
    faces = {f['id']:f for f in geo['faces']}
    assigned = {role:[faces.pop(result['bindings'][f'{role}:{i}']) for i in range(len(rules))]
                for role,rules in recipe['selectors'].items()}
    if not faces:
        raise ValueError('no_remaining_wall')
    assigned[recipe['remaining_wall']] = list(faces.values())
    thickness = recipe['first_height_m'] * (recipe['growth']**recipe['layers']-1)/(recipe['growth']-1)
    if 2*thickness >= (geo['min_planar_gap_m'] or min(geo['extent_m'])):
        raise ValueError('layer_stack_exceeds_clearance')
    cad = dict(roles=assigned, volume_m3=geo['volume_m3'], extent_m=geo['extent_m'], total_thickness_m=thickness)
    if any('circular_rims' in face for face in geo['faces']):
        cad.update(source_sha256=result['audit']['sha256'], length_unit=result['audit']['length_unit'])
    return cad


def check_binding(quality, params):
    zones = quality['zones']
    if zones.keys() != set(params['zones'].values()):
        raise ValueError(f'incomplete_boundary_coverage:{sorted(zones)}')
    cad = params.get('cad')
    if cad:
        tol = params['recipe']['tolerance']
        if not math.isclose(cad['volume_m3'],quality['volume_m3'],rel_tol=tol):
            raise ValueError(f"CAD_volume_mismatch:{quality['volume_m3']}")
        for role,faces in cad['roles'].items():
            zone = zones[params['zones'][role]]
            area = math.fsum(f['area_m2'] for f in faces)
            centroid = [math.fsum(f['area_m2']*f['centroid_m'][k] for f in faces)/area for k in range(3)]
            if (not math.isclose(area,zone['area_m2'],rel_tol=tol) or
                    math.dist(centroid,zone['centroid_m']) > tol*math.sqrt(area)):
                raise ValueError(f'CAD_area_or_centroid_mismatch:{role}:{zone}')
            if all(f['planar'] for f in faces):
                normal = [math.fsum(f['area_m2']*f['outward_normal'][k] for f in faces)/area for k in range(3)]
                if math.dist(normal,zone['mean_normal']) > tol:
                    raise ValueError('CAD_normal_mismatch:'+role)
            zone['cad_faces'] = [f['id'] for f in faces]


def _mesh_transaction(store):
    from ..tx.spec_compiler import _unique_fields

    transaction = receipt = None
    for row in store.list_transactions():
        if row['layer'] != 'mesh' or row['status'] != 'committed':
            continue
        patch = json.loads(row['request_json'], object_pairs_hook=_unique_fields).get('patch', {})
        record = json.loads(row['readback_json'], object_pairs_hook=_unique_fields) if row['readback_json'] else {}
        if not isinstance(record, dict):
            raise ValueError('invalid_mesh_readback')
        if row.get('resolution') or 'mesh_rel_path' not in record:
            if 'build_mesh' in patch:
                raise ValueError('unbound_mesh_transaction')
            continue
        if patch and (patch.keys() != {'build_mesh'} or patch['build_mesh'] is not True):
            raise ValueError('unbound_mesh_transaction')
        if receipt is not None:
            raise ValueError('one_committed_mesh_required')
        if record.get('tx_id') != row['tx_id']:
            raise ValueError('mesh_transaction_mismatch')
        transaction, receipt = row, record
    return transaction, receipt


def committed_mesh_receipt(store):
    """Return the unique mesh transaction record, not a solver authorization."""
    return _mesh_transaction(store)[1]


def _mesh_source(store, spec):
    project = store.run_dir.parent.parent
    path = project / spec['source']['rel_path']
    source = resolve_confined_path(path, [project])
    if not source.is_relative_to(project / 'inputs') or source != path:
        raise ValueError('mesh_source_mismatch')
    return source


def _digest(store, path, *, project=False):
    from ..post.facts import RunFacts

    if isinstance(store, RunFacts):
        root = store.run_dir.parent.parent if project else store.run_dir
        store.watch(path.relative_to(root).as_posix(), project=project)
        return store.file_digest(path, sha256_file)
    return sha256_file(path)


def _verify_native_observations(root, receipt, quality):
    from ..tx.spec_compiler import _unique_fields

    if native_mesh_check(root / 'native-check.trn') != receipt.get('native_check'):
        raise ValueError('native_mesh_check_mismatch')
    text = (root / 'native-quality.trn').read_bytes().decode('ascii', errors='replace')
    ranges = json.loads((root / 'ranges.json').read_bytes(), object_pairs_hook=_unique_fields)
    for key in ('orthogonal-quality', 'aspect-ratio', 'cell-equiangle-skew'):
        pair = ranges[key]
        low, high = (1., math.inf) if key == 'aspect-ratio' else (0., 1.)
        if (not isinstance(pair, list) or len(pair) != 2
                or not all(type(v) in (float, int) and math.isfinite(v) for v in pair)
                or not low <= pair[0] <= pair[1] <= high):
            raise ValueError('invalid_native_quality_ranges')
    if any(text.count(label) != 1 for label in ('Minimum Orthogonal Quality', 'Maximum Aspect Ratio')):
        raise ValueError('missing_native_quality')
    native = native_quality_readings(text, ranges)
    metrics = dict(native, min_cell_volume=quality['cff_diagnostics']['min_cell_volume'])
    if native != receipt.get('native_quality') or metrics != quality['metrics']:
        raise ValueError('native_quality_mismatch')


def _mesh_gate(quality, recipe):
    poly = 7 in quality.get('cell_types', ()) or recipe['method'] in ('gmsh-hxt-bl-poly', 'fluent-watertight-polyhexcore')
    return native_gate(quality['metrics'], recipe['profile'], polyhedra=poly)


def _verify_topology(receipt, spec):
    expected = {b["zone"]: b["kind"] for b in spec["expanded_boundaries"].values()}
    expected_regions = sorted(r["zone"] for r in spec["topology"]["regions"].values())
    topology = receipt.get('topology') or {}
    if 'boundary_areas' in receipt:
        areas = receipt['boundary_areas']
        if (not expected.keys() <= areas.keys() or
                any(type(a) not in (int, float) or not 0 < a < math.inf for a in areas.values())):
            raise ValueError('mesh_boundary_mismatch')
    if spec['mesh_intent']['recipe'].get('workflow_tasks'):
        obs_cells = set(topology.get('cell_zones') or [])
        obs_bcs = topology.get('boundary_zones') or {}
        if not set(expected_regions).issubset(obs_cells) or any(obs_bcs.get(z) != k for z, k in expected.items()):
            raise ValueError('mesh_topology_mismatch')
    elif topology != dict(cell_zones=expected_regions, boundary_zones=expected):
        raise ValueError('mesh_topology_mismatch')


def _verify_mesh_files(store, path, receipt, group):
    from ..tx.spec_compiler import _unique_fields

    quality = receipt['quality']
    if not isinstance(quality, dict) or not isinstance(quality.get('metrics'), dict):
        raise ValueError('invalid_mesh_quality_receipt')
    folder = path.parent.relative_to(store.run_dir)
    required = dict(_MESH_FILES)
    if 'native_volume' in receipt:
        required['native-volume.json'] = 'native_mesh_volume'
    expected = {(folder / name).as_posix(): role for name, role in required.items()}
    files = group['files'] if group is not None else store.list_artifacts()
    rows = {a['rel_path']: a for a in files if a['rel_path'] in expected}
    if group is not None and (len(files) != len(expected) or rows.keys() != expected.keys()):
        raise ValueError('incomplete_mesh_publication')
    for name, role in required.items():
        rel = (folder / name).as_posix()
        row = rows.get(rel)
        target = resolve_confined_path(store.run_dir / rel, [store.run_dir])
        if not row and name in ('selected.json', 'quality.json'):
            # Older receipts can predate JSON registration. Never promote a loose selection.
            if name == 'selected.json' and (target.is_file() or rows):
                raise FileNotFoundError('mesh_binding_not_registered')
            continue
        native_key = _NATIVE_FILES.get(name)
        if native_key and not quality.get(native_key):
            raise FileNotFoundError('native_quality_revalidation_required:' + native_key)
        digest = _digest(store, target)
        if native_key and digest != quality[native_key]:
            raise ValueError('native_quality_changed:' + name)
        if name == 'native-volume.json' and (digest != quality['native_volume_sha256'] or
                json.loads(target.read_bytes(), object_pairs_hook=_unique_fields) != receipt['native_volume']):
            raise ValueError('native_volume_changed')
        if name == 'volume.cas.h5' and digest != receipt['mesh_sha256']:
            raise ValueError('mesh_binding_changed')
        if row and (row['role'] != role or row['producer'] != 'cfd_transaction' or row.get('pruned')
                    or row['size_bytes'] != target.stat().st_size or row['sha256'] != digest):
            raise ValueError('mesh_binding_changed')
        if name in ('selected.json', 'quality.json'):
            saved = json.loads(target.read_bytes(), object_pairs_hook=_unique_fields)
            if canonical_digest(saved) != canonical_digest(receipt if name == 'selected.json' else quality):
                raise ValueError('mesh_binding_readback_mismatch')
    if group is not None or ('native_quality' in receipt and 'cff_diagnostics' in quality):
        _verify_native_observations(path.parent, receipt, quality)
    elif native_mesh_check(path.parent / 'native-check.trn') != receipt.get('native_check'):
        raise ValueError('native_mesh_check_mismatch')
    if group is not None:
        areas = {name: z['area_m2'] for name, z in quality['zones'].items()}
        if (receipt['cell_count'] != quality['cell_count'] or quality['non_positive_cell_count']
                or areas != receipt['boundary_areas']):
            raise ValueError('mesh_quality_mismatch')


def _verified_mesh(store, spec, *, solver=False):
    from ..store._publication import verified_group

    row, receipt = _mesh_transaction(store)
    if receipt is None:
        raise FileNotFoundError('committed_mesh_missing')
    if receipt['method'] != spec['mesh_intent']['recipe']['method']:
        raise ValueError('mesh_transaction_mismatch')
    root = store.run_dir / MESHING_METHODS[receipt['method']].output_subdir
    path = resolve_confined_path(root / receipt['tx_id'] / 'volume.cas.h5', [store.run_dir])
    if (receipt['mesh_rel_path'] != path.relative_to(store.run_dir).as_posix()
            or path.parent.parent != root or path.parent.name != receipt['tx_id']):
        raise ValueError('mesh_path_mismatch')
    if type(receipt['cell_count']) is not int or receipt['cell_count'] <= 0:
        raise ValueError('invalid_mesh_cell_count')
    if spec['mesh_intent']['recipe'].get('max_cells') is not None and receipt['cell_count'] > spec['mesh_intent']['recipe']['max_cells']:
        raise ValueError('cell_budget_exceeded')
    if (receipt['input_sha256'] != spec['source']['sha256']
            or store.get_boundary_areas() != receipt['boundary_areas']):
        raise ValueError('mesh_binding_changed')
    _verify_topology(receipt, spec)
    group = verified_group(store, 'mesh', tx_id=receipt['tx_id'])
    if group is None and 'attempt_id' in receipt:
        raise ValueError('incomplete_mesh_publication')
    anchor = store.verify_spec_snapshot_integrity()
    if not anchor['ok'] or ((solver or group is not None) and not anchor['anchored']):
        raise ValueError('mesh_snapshot_required')
    if anchor['anchored']:
        if anchor['spec'] != spec or _digest(store, _mesh_source(store, spec), project=True) != receipt['input_sha256']:
            raise ValueError('mesh_source_changed')
    from ..tx.binding import verify_recorded_preview
    request = json.loads(row['request_json'])
    if verify_recorded_preview(store, row, request, anchor):
        from .execution import mesh_cores
        cores = mesh_cores(spec)
        context = request['context']
        if (not group or not receipt.get('attempt_id') or context.get('required_actions') != ['mesh', 'qualify']
                or context.get('session') != dict(mode='meshing', dimension=3, cores=cores)
                or type(receipt['signature'].get('cores')) is not int or receipt['signature']['cores'] != cores):
            raise ValueError('unbound_mesh_transaction')
    if group is not None:
        dependencies = group['dependencies']
        if (request.get('patch', {}).get('build_mesh') is not True
                or request.get('snapshot_sha256') != anchor['snapshot_file_sha256']
                or request['compiled_ops'][0]['op_type'] != 'build_mesh'
                or request['compiled_ops'][0]['params']['recipe'] != spec['mesh_intent']['recipe']
                or request['compiled_ops'][0]['params']['sha256'] != receipt['input_sha256']
                or dependencies.get('snapshot_sha256') != anchor['snapshot_file_sha256']
                or dependencies.get('input_sha256') != receipt['input_sha256']
                or request['context']['host'] != receipt['host']):
            raise ValueError('unbound_mesh_transaction')
    _verify_mesh_files(store, path, receipt, group)
    return path, receipt, _mesh_gate(receipt['quality'], spec['mesh_intent']['recipe'])


def verified_mesh_receipt(store, spec):
    try:
        path, receipt, gate = _verified_mesh(store, spec, solver=True)
    except OSError as exc:
        raise ValueError(f'mesh_evidence_unavailable:{exc}') from exc
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError('invalid_mesh_readback') from exc
    if gate['overall_verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('native_mesh_quality_failed')
    return path, receipt


def selected_mesh(store, spec):
    path, receipt = verified_mesh_receipt(store, spec)
    return path, dict(kind='case', sha256=receipt['mesh_sha256'], dimension=3, coord_unit='m',
                      cell_count=receipt['cell_count'])


def audit_mesh_receipt(store, spec):
    """Replay the solver's mesh checks, never a caller-supplied profile or metric."""
    if spec.get('schema_version') != 4 or not spec.get('mesh_intent', {}).get('recipe'):
        return dict(verdict=Verdict.UNKNOWN.value, reason='no_controlled_mesh_recipe')
    try:
        _, receipt, gate = _verified_mesh(store, spec)
    except FileNotFoundError as exc:
        return dict(verdict=Verdict.UNKNOWN.value, reason=str(exc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        return dict(verdict=Verdict.BLOCKED.value, reason=str(exc))
    quality = receipt['quality']
    return dict(verdict=gate['overall_verdict'], evidence_source='committed_mesh',
                tx_id=receipt['tx_id'], mesh_sha256=receipt['mesh_sha256'],
                native_report_sha256=quality['native_report_sha256'],
                native_check_sha256=quality['native_check_sha256'], native_check=receipt['native_check'],
                topology=receipt['topology'], native_ranges_sha256=quality['native_ranges_sha256'], quality_gate=gate)
