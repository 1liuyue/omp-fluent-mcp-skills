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
from ..store import sha256_file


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
        if tx['layer'] != 'mesh' or tx['status'] != 'rolled_back' or not tx['error_json']:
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
    result = inspect_fluid(path, executable, cad_selectors(spec['mesh']))
    return bind_step_features(result, spec)


def bind_step_features(result, spec):
    """Build the same CAD groups and layer clearances for live and replayed features."""
    recipe = spec['mesh']
    if result['status'] != 'matched':
        raise ValueError(f"{result['status']}:{result.get('reason',result.get('candidates'))}")
    if result['audit']['length_unit'] != spec['source']['coord_unit']:
        raise ValueError('declared_STEP_unit_mismatch')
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
    return dict(roles=assigned,volume_m3=geo['volume_m3'],extent_m=geo['extent_m'],total_thickness_m=thickness)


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


def committed_mesh_receipt(store):
    """Return the unique mesh transaction record, not a solver authorization."""
    receipt = None
    for row in store.list_transactions():
        if row['layer'] != 'mesh' or row['status'] != 'committed' or row['readback_json'] is None:
            continue
        record = json.loads(row['readback_json'])
        if not isinstance(record, dict):
            raise ValueError('invalid_mesh_readback')
        if 'mesh_rel_path' not in record:
            continue
        if receipt is not None:
            raise ValueError('one_committed_mesh_required')
        if record.get('tx_id') != row['tx_id']:
            raise ValueError('mesh_transaction_mismatch')
        receipt = record
    return receipt


def _verified_mesh(store, spec):
    receipt = committed_mesh_receipt(store)
    if receipt is None:
        raise FileNotFoundError('committed_mesh_missing')
    if receipt['method'] != spec['mesh']['method']:
        raise ValueError('mesh_transaction_mismatch')
    root = store.run_dir/MESHING_METHODS[spec['mesh']['method']].output_subdir
    path = resolve_confined_path(store.run_dir/receipt['mesh_rel_path'], [store.run_dir])
    if path != root / receipt['tx_id'] / 'volume.cas.h5':
        raise ValueError('mesh_path_mismatch')
    if (receipt['input_sha256']!=spec['source']['sha256'] or sha256_file(path)!=receipt['mesh_sha256']
            or store.get_boundary_areas()!=receipt['boundary_areas']):
        raise ValueError('mesh_binding_changed')
    quality = receipt['quality']
    if not isinstance(quality, dict) or not isinstance(quality.get('metrics'), dict):
        raise ValueError('invalid_mesh_quality_receipt')
    for filename, key in (('native-quality.trn', 'native_report_sha256'), ('ranges.json', 'native_ranges_sha256'),
                          ('native-check.trn', 'native_check_sha256')):
        if not quality.get(key):
            raise FileNotFoundError('native_quality_revalidation_required:' + key)
        report = resolve_confined_path(path.parent / filename, [store.run_dir])
        if sha256_file(report) != quality[key]:
            raise ValueError('native_quality_changed:' + filename)
        if key == 'native_check_sha256' and native_mesh_check(report) != receipt.get('native_check'):
            raise ValueError('native_mesh_check_mismatch')
    expected = {v['zone']: spec['boundaries'][r]['kind'] for r, v in spec['bindings'].items()}
    expected_regions = (
        sorted(spec['region_bindings'].values())
        if spec.get('schema_version') == 3
        else sorted(spec['regions'])
    )
    topology = receipt.get('topology') or {}
    if spec.get('mesh', {}).get('workflow_tasks'):
        obs_cells = set(topology.get('cell_zones') or [])
        obs_bcs = topology.get('boundary_zones') or {}
        if not set(expected_regions).issubset(obs_cells) or any(obs_bcs.get(z) != k for z, k in expected.items()):
            raise ValueError('mesh_topology_mismatch')
    elif topology != dict(cell_zones=expected_regions, boundary_zones=expected):
        raise ValueError('mesh_topology_mismatch')
    if spec.get('mesh', {}).get('max_cells') is not None and receipt['cell_count'] > spec['mesh']['max_cells']:
        raise ValueError('cell_budget_exceeded')
    poly=7 in quality.get('cell_types',[]) or receipt['method'] in ('gmsh-hxt-bl-poly','fluent-watertight-polyhexcore')
    gate=native_gate(quality['metrics'],spec['mesh']['profile'],polyhedra=poly)
    return path, receipt, gate


def verified_mesh_receipt(store, spec):
    try:
        path, receipt, gate = _verified_mesh(store, spec)
    except OSError as exc:
        raise ValueError(f'mesh_evidence_unavailable:{exc}') from exc
    if gate['overall_verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('native_mesh_quality_failed')
    return path, receipt


def selected_mesh(store, spec):
    path, receipt = verified_mesh_receipt(store, spec)
    return path, dict(kind='case', sha256=receipt['mesh_sha256'], dimension=3, coord_unit='m',
                      cell_count=receipt['cell_count'])


def audit_mesh_receipt(store, spec):
    """Replay the solver's mesh checks, never a caller-supplied profile or metric."""
    if spec.get('schema_version') not in (2, 3) or not spec.get('mesh'):
        return dict(verdict=Verdict.UNKNOWN.value, reason='no_controlled_mesh_recipe')
    try:
        _, receipt, gate = _verified_mesh(store, spec)
    except FileNotFoundError as exc:
        return dict(verdict=Verdict.UNKNOWN.value, reason=str(exc))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return dict(verdict=Verdict.BLOCKED.value, reason=str(exc))
    quality = receipt['quality']
    return dict(verdict=gate['overall_verdict'], evidence_source='committed_mesh',
                tx_id=receipt['tx_id'], mesh_sha256=receipt['mesh_sha256'],
                native_report_sha256=quality['native_report_sha256'],
                native_check_sha256=quality['native_check_sha256'], native_check=receipt['native_check'],
                topology=receipt['topology'], native_ranges_sha256=quality['native_ranges_sha256'], quality_gate=gate)
