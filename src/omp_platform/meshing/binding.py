"""Mesh intent, CAD correspondence and immutable, transaction-owned solver input."""
import json
import math
from .methods import MESHING_METHODS
from .quality import native_gate
from ..verdicts import MECHANICAL_MAX_VERDICT
from ..geometry.features import inspect_fluid
from ..security import resolve_confined_path
from ..store import sha256_file


def cad_binding(path, spec, executable):
    recipe = spec['mesh']
    selectors = {f'{role}:{i}': rule for role,rules in recipe['selectors'].items() for i,rule in enumerate(rules)}
    result = inspect_fluid(path, executable, selectors)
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


def selected_mesh(store, spec):
    committed = [json.loads(row['readback_json']) for row in store.list_transactions()
                 if row['layer']=='mesh' and row['status']=='committed' and 'mesh_rel_path' in row['readback_json']]
    if len(committed)!=1:
        raise ValueError('one_committed_mesh_required')
    receipt = committed[0]
    root = store.run_dir/MESHING_METHODS[spec['mesh']['method']].output_subdir
    path = resolve_confined_path(store.run_dir/receipt['mesh_rel_path'],[store.run_dir],must_exist=True)
    if not path.is_relative_to(root) or path.parent.name!=receipt['tx_id'] or path.name!='volume.cas.h5':
        raise ValueError('mesh_path_mismatch')
    if (receipt['input_sha256']!=spec['source']['sha256'] or sha256_file(path)!=receipt['mesh_sha256']
            or store.get_boundary_areas()!=receipt['boundary_areas']):
        raise ValueError('mesh_binding_changed')
    quality=receipt['quality']
    if 'native_report_sha256' not in quality:
        raise ValueError('native_quality_revalidation_required')
    if sha256_file(path.parent/'native-quality.trn')!=quality['native_report_sha256']:
        raise ValueError('native_quality_changed')
    poly=7 in quality.get('cell_types',[]) or receipt['method'] in ('gmsh-hxt-bl-poly','fluent-watertight-polyhexcore')
    gate=native_gate(quality['metrics'],spec['mesh']['profile'],polyhedra=poly)
    if gate['overall_verdict']!=MECHANICAL_MAX_VERDICT.value:
        raise ValueError('native_mesh_quality_failed')
    return path,dict(kind='case',sha256=receipt['mesh_sha256'],dimension=3,coord_unit='m',cell_count=receipt['cell_count'])
