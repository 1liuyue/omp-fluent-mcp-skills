"""Isolated OCC assembly mesher. Only JSON data crosses the process boundary."""
from collections import defaultdict
import json
import math
from pathlib import Path

import numpy as np

from omp_platform.geometry.features import match_faces
from omp_platform.meshing.gmsh_volume import volume_block, write_fluent


def _assembly(model, source):
    occ = model.occ
    occ.importShapes(source, highestDimOnly=False)
    occ.synchronize()
    volumes = sorted(tag for _, tag in model.getEntities(3))
    if len(volumes) < 2:
        raise ValueError('expected_multiple_STEP_solids')
    if any(len(occ.getSurfaceLoops(tag)[0]) != 1 for tag in volumes):
        raise ValueError('internal_void_requires_review')
    original = [occ.getMass(3, tag) for tag in volumes]
    parts = [(3, tag) for tag in volumes]
    _, history = occ.fragment(parts[:1], parts[1:])
    occ.synchronize()
    # Exactly one distinct output solid for each input, including nested/identical bodies.
    mapped = [[t for d, t in entries if d == 3] for entries in history]
    if (len(mapped) != len(parts) or any(len(tags) != 1 for tags in mapped)
            or len({tags[0] for tags in mapped}) != len(parts)
            or {tags[0] for tags in mapped} != {t for _, t in model.getEntities(3)}):
        raise ValueError('overlapping_or_split_STEP_solids')
    bodies, owners = {}, defaultdict(list)
    for (tag,), before in zip(mapped, original, strict=True):
        volume = occ.getMass(3, tag)
        if not 0 < volume < math.inf or not math.isclose(volume, before, rel_tol=1e-7):
            raise ValueError('STEP_volume_changed_on_fragment')
        bodies[tag] = dict(volume_m3=volume, centroid_m=list(occ.getCenterOfMass(3, tag)))
        for _, face in model.getBoundary([(3, tag)], combined=False, oriented=False):
            if tag in owners[face] or len(owners[face]) >= 2:
                raise ValueError('non_manifold_STEP_surface')
            owners[face].append(tag)
    if set(owners) != {t for _, t in model.getEntities(2)}:
        raise ValueError('unowned_STEP_surface')
    faces = {}
    for tag, adjacent in owners.items():
        surface = model.getType(2, tag)
        area = occ.getMass(2, tag)
        if not 0 < area < math.inf:
            raise ValueError('invalid_STEP_area')
        normal = None
        if surface == 'Plane':
            normal = model.getNormal(tag, [0., 0.]).tolist()
        faces[tag] = dict(id=str(tag), owners=adjacent, area_m2=area, centroid_m=list(occ.getCenterOfMass(2, tag)),
                          surface=surface, planar=surface == 'Plane', plane_normal=normal,
                          outward_normal=normal if len(adjacent) == 1 else None)
    return bodies, faces


def _bind(bodies, faces, params):
    cfg = params['recipe']
    assignments = {}
    for role, rule in cfg['volumes'].items():
        matches = [tag for tag, body in bodies.items()
                   if ('centroid_m' not in rule or math.dist(body['centroid_m'], rule['centroid_m']) <= 1e-8)
                   and ('volume_m3' not in rule or math.isclose(body['volume_m3'], rule['volume_m3'], rel_tol=1e-6))]
        if len(matches) != 1 or matches[0] in assignments:
            raise ValueError(f'non_unique_volume:{role}:{matches}')
        assignments[matches[0]] = role
    if assignments.keys() != bodies.keys():
        raise ValueError('incomplete_volume_coverage')
    exterior, shared = defaultdict(list), defaultdict(list)
    for tag, row in faces.items():
        regions = [assignments[t] for t in row['owners']]
        if len(regions) == 1:
            exterior[regions[0]].append(row)
        else:
            shared[frozenset(regions)].append(row)

    def select(role, candidates, rules):
        if not rules:
            raise ValueError('missing_face_selector:' + role)
        if any('normal' in rule for rule in rules) and any(len(f['owners']) > 1 for f in candidates):
            raise ValueError('Shared faces have no unique outward normal: ' + role)
        result = match_faces(candidates, {str(i): r for i, r in enumerate(rules)})
        if result['status'] != 'matched':
            raise ValueError(f"ambiguous_face:{role}:{result['candidates']}")
        return [int(v) for v in result['bindings'].values()]

    groups = defaultdict(dict)
    contacts = defaultdict(list)
    for role, contact in params['contacts'].items():
        contacts[frozenset((contact['region_a'], contact['region_b']))].append(role)
    if contacts.keys() != shared.keys():
        raise ValueError('declared_contacts_do_not_match_STEP_adjacency')
    for pair, roles in contacts.items():
        remaining = {int(f['id']) for f in shared[pair]}
        for role in roles:
            contact = params['contacts'][role]
            if len(roles) == 1 and role not in cfg['interface_selectors']:
                tags = sorted(remaining)
            else:
                tags = select(role, shared[pair], cfg['interface_selectors'].get(role))
            if not remaining.issuperset(tags):
                raise ValueError('duplicate_contact_surface:' + role)
            remaining.difference_update(tags)
            groups[contact['region_a']][contact['zone']] = tags
            groups[contact['region_b']][contact['shadow_zone']] = tags
        if remaining:
            raise ValueError('unassigned_contact_surface')
    for region in assignments.values():
        rows = exterior[region]
        remaining = {int(f['id']) for f in rows}
        wall = cfg['remaining_walls'].get(region)
        for role, bc in params['boundaries'].items():
            if bc['region'] != region or role == wall:
                continue
            tags = select(role, rows, cfg['selectors'].get(role))
            if not remaining.issuperset(tags):
                raise ValueError('duplicate_boundary_surface:' + role)
            remaining.difference_update(tags)
            groups[region][bc['zone']] = tags
        if bool(wall) != bool(remaining):
            raise ValueError('incomplete_or_empty_remaining_wall:' + region)
        if wall:
            groups[region][params['boundaries'][wall]['zone']] = sorted(remaining)
    return assignments, groups


def _measure_surfaces(model, faces, points, tolerance):
    for tag, face in faces.items():
        kinds, ids, conn = model.mesh.getElements(2, tag)
        if list(kinds) != [2] or not len(ids[0]):
            raise ValueError('expected_linear_triangles')
        xyz = np.asarray([points[int(n)] for n in conn[0]]).reshape(-1, 3, 3)
        a, b, c = xyz.transpose(1, 0, 2)
        area = .5 * np.linalg.norm(np.cross(b-a, c-a), axis=1)
        if not np.isfinite(area).all() or area.min() <= 0:
            raise ValueError('invalid_surface_triangle')
        center = np.average((a+b+c)/3, axis=0, weights=area)
        if (not math.isclose(float(area.sum()), face['area_m2'], rel_tol=tolerance)
                or math.dist(center, face['centroid_m']) > tolerance * math.sqrt(face['area_m2'])):
            raise ValueError(f'CAD_area_or_centroid_mismatch:{tag}')
        face.update(mesh_area_m2=float(area.sum()), triangles=len(area))


def _equivolume_ratio(vertices):
    """Tet volume / volume of a regular tet with the same circumradius (1 - volume skew)."""
    edges = vertices[:, 1:] - vertices[:, :1]
    rhs = .5 * np.einsum('ijk,ijk->ij', edges, edges)
    try:
        center = np.linalg.solve(edges, rhs[..., None])[..., 0]
    except np.linalg.LinAlgError as exc:
        raise ValueError('degenerate_tetrahedron') from exc
    radius = np.linalg.norm(center, axis=1)
    if not np.isfinite(radius).all() or np.any(radius <= 0):
        raise ValueError('invalid_circumradius')
    ratio = np.linalg.det(edges) * (3 * math.sqrt(3) / 16) / radius**3
    if not np.isfinite(ratio).all() or np.any(ratio <= 0) or np.any(ratio > 1 + 1e-10):
        raise ValueError('invalid_equivolume_ratio')
    return np.minimum(ratio, 1.)


def _screen_tetrahedra(points, connectivity, limit, role):
    worst = math.inf
    for start in range(0, len(connectivity), 4 * 16384):
        ids = connectivity[start:start + 4 * 16384]
        vertices = np.asarray([points[int(n)] for n in ids]).reshape(-1, 4, 3)
        ratios = _equivolume_ratio(vertices)
        index = int(ratios.argmin())
        if ratios[index] < worst:
            worst = float(ratios[index])
            location = vertices[index].mean(axis=0).tolist()
    if worst < limit:
        raise ValueError(f'low_equivolume_ratio:{role}:{worst}<{limit}:center_m={location}')
    return dict(min_equivolume_ratio=worst, worst_equivolume_center_m=location)


def _mesh(gmsh, params, bodies, faces, path):
    cfg = params['recipe']
    model = gmsh.model
    assignments, groups = _bind(bodies, faces, params)
    gmsh.option.setNumber('Mesh.MeshSizeMax', cfg['max_size_m'])
    gmsh.option.setNumber('Mesh.MeshSizeFromCurvature', 24)
    gmsh.option.setNumber('Mesh.Algorithm3D', 10)
    lower_bound = sum(v['volume_m3'] for v in bodies.values()) / cfg['max_size_m']**3
    if lower_bound > cfg['max_cells']:
        raise ValueError('cell_budget_exceeded_by_uniform_size_estimate')
    model.mesh.generate(3)
    if cfg['optimize_netgen']:
        model.mesh.optimize('Netgen')
    total = sum(map(len, model.mesh.getElements(3)[1]))
    if not 0 < total <= cfg['max_cells']:
        raise ValueError(f'cell_budget_exceeded:{total}')
    tags, coordinates, _ = model.mesh.getNodes()
    if not np.isfinite(coordinates).all():
        raise ValueError('invalid_mesh_coordinates')
    points = dict(zip(map(int, tags), coordinates.reshape(-1, 3), strict=True))
    _measure_surfaces(model, faces, points, cfg['tolerance'])
    blocks, zones, conditions, measurements = [], {}, {}, {}
    node_offset = cell_offset = 0
    for tag, role in assignments.items():
        region = params['regions'][role]
        elements = model.mesh.getElements(3, tag)
        if list(elements[0]) != [4] or not len(elements[1][0]):
            raise ValueError('expected_linear_tetrahedra:' + role)
        ids = elements[1][0]
        volumes = model.mesh.getElementQualities(ids, 'volume')
        quality = model.mesh.getElementQualities(ids, 'minSICN')
        if (not np.isfinite(volumes).all() or volumes.min() <= 0 or not np.isfinite(quality).all()
                or quality.min() <= 0 or quality.min() < cfg['min_sicn']):
            raise ValueError('invalid_or_low_quality_tetrahedra:' + role)
        screen = _screen_tetrahedra(points, elements[2][0], params['min_equivolume_ratio'], role)
        volume = float(volumes.sum())
        if not math.isclose(volume, bodies[tag]['volume_m3'], rel_tol=cfg['tolerance']):
            raise ValueError('CAD_volume_mismatch:' + role)
        interior = f'interior-{len(blocks)+1}'
        xyz, types, rows = volume_block(model, points, groups[role], elements, interior,
                                        node_offset=node_offset, cell_offset=cell_offset)
        if interior in rows:
            conditions[interior] = 'interior'
        blocks.append((region['zone'], region['kind'], xyz, types))
        zones.update(rows)
        node_offset += len(xyz)
        cell_offset += len(types)
        measurements[role] = dict(**region, **screen, solid_id=tag, cell_count=len(types), min_sicn=float(quality.min()),
                                  volume_m3=volume, min_volume_m3=float(volumes.min()), surfaces=groups[role])
    for bc in params['boundaries'].values():
        conditions[bc['zone']] = bc['kind']
    for contact in params['contacts'].values():
        conditions[contact['zone']] = conditions[contact['shadow_zone']] = 'wall'
    if cell_offset != total:
        raise ValueError('incomplete_regional_cells')
    write_fluent(path, blocks, zones, conditions)
    return dict(cell_count=total, regions=measurements, zones=conditions, coord_unit='m', topology='tet',
                min_equivolume_ratio_required=params['min_equivolume_ratio'])


def generate(params, path):
    import gmsh
    if gmsh.isInitialized():
        raise ValueError('gmsh_session_already_owned')
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.option.setNumber('General.NumThreads', 1)
        gmsh.option.setString('Geometry.OCCTargetUnit', 'M')
        gmsh.model.add('assembly')
        bodies, faces = _assembly(gmsh.model, params['source_path'])
        result = dict(version=gmsh.__version__, bodies=bodies, faces=faces)
        if 'recipe' in params:
            result.update(_mesh(gmsh, params, bodies, faces, path))
        return result
    finally:
        gmsh.finalize()


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    result = generate(json.loads(args.job.read_bytes()), args.out.parent/'regional.msh')
    args.out.write_text(json.dumps(result, allow_nan=False), encoding='utf-8')
