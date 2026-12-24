"""Isolated planar mesher. Shared curves become two independently numbered contact traces."""
from collections import defaultdict
from itertools import pairwise
import json
import math
from pathlib import Path

import numpy as np

from omp_platform.meshing.gmsh_volume import volume_block, write_fluent


def _primitive(occ, shape):
    if 'box_m' in shape:
        x, y, right, top = shape['box_m']
        return 2, occ.addRectangle(x, y, 0, right-x, top-y)
    radius = shape['radius_m']
    return 2, occ.addDisk(*shape['center_m'], 0, radius, radius)


def _tri_domains(occ, cfg):
    for role, shape in cfg['regions'].items():
        faces = [_primitive(occ, s) for s in shape['add']]
        if len(faces) > 1:
            faces, _ = occ.fuse(faces[:1], faces[1:])
        for cut in shape['subtract']:
            before = math.fsum(occ.getMass(*f) for f in faces)
            faces, _ = occ.cut(faces, [_primitive(occ, cut)])
            if not faces or math.fsum(occ.getMass(*f) for f in faces) >= before:
                raise ValueError('ineffective_or_empty_cut:' + role)
        if len(faces) != 1:
            raise ValueError('disconnected_region:' + role)
        yield role, faces[0]


def _inside(box, x, y):
    a, b, c, d = box
    return a < x < c and b < y < d


def _quad_domains(occ, cfg):
    # Split at every primitive and sizing transition; project refinement along each
    # grid axis to keep opposite transfinite edges compatible without hanging nodes.
    shapes = cfg['regions']
    boxes = [s['box_m'] for shape in shapes.values() for s in shape['add']+shape['subtract']]
    boxes.extend(r['box_m'] for r in cfg['refinements'])
    for selectors in (cfg['selectors'], cfg['interface_selectors']):
        boxes.extend(s['box_m'] for rows in selectors.values() for s in rows)
    xs, ys = [sorted({v for box in boxes for v in box[i::2]}) for i in (0, 1)]
    effective = set()
    estimate = 0
    for a, c in pairwise(xs):
        for b, d in pairwise(ys):
            x, y = (a+c)/2, (b+d)/2
            owner = None
            for role, shape in shapes.items():
                if not any(_inside(s['box_m'], x, y) for s in shape['add']):
                    continue
                cut = next((i for i, s in enumerate(shape['subtract']) if _inside(s['box_m'], x, y)), None)
                if cut is not None:
                    effective.add((role, cut))
                    continue
                if owner is not None:
                    raise ValueError('overlapping_regions')
                owner = role
            if owner is not None:
                estimate += _divisions(cfg, 0, a, c)*_divisions(cfg, 1, b, d)
                if estimate > cfg['max_cells']:
                    raise ValueError('cell_budget_exceeded')
                yield owner, (2, occ.addRectangle(a, b, 0, c-a, d-b))
    if len(effective) != sum(len(r['subtract']) for r in shapes.values()):
        raise ValueError('ineffective_cut')


def _divisions(cfg, axis, lo, hi):
    size = cfg['max_size_m']
    for ref in cfg['refinements']:
        left, right = ref['box_m'][axis::2]
        if left < (lo+hi)/2 < right:
            size = min(size, ref['size_m'])
    return max(1, math.ceil((hi-lo)/size - 1e-10))


def _assemble(model, cfg):
    occ = model.occ
    build = _quad_domains if cfg['topology'] == 'quad' else _tri_domains
    parts = list(build(occ, cfg))
    if {r for r, _ in parts} != cfg['regions'].keys():
        raise ValueError('empty_planar_region')
    faces = [f for _, f in parts]
    areas = [occ.getMass(*f) for f in faces]
    mapped = [[f] for f in faces]
    if len(faces) > 1:
        _, mapped = occ.fragment(faces[:1], faces[1:])
    occ.synchronize()
    regions, seen = defaultdict(list), set()
    for (role, _), area, rows in zip(parts, areas, mapped, strict=True):
        if len(rows) != 1 or rows[0] in seen or rows[0][0] != 2:
            raise ValueError('overlapping_regions:' + role)
        if area <= 0 or not math.isclose(area, occ.getMass(*rows[0]), rel_tol=1e-7):
            raise ValueError('fragment_changed_area:' + role)
        seen.add(rows[0])
        regions[role].append(rows[0])
    if seen != set(model.getEntities(2)):
        raise ValueError('unbound_planar_surface')
    edges = defaultdict(list)
    for role, surfaces in regions.items():
        for _, edge in model.getBoundary(surfaces, combined=True, oriented=False):
            edges[edge].append(role)
    return regions, edges


def _bounds(model, edge):
    if model.getType(1, edge) == 'Line':
        ends = [model.getValue(0, tag, [])[:2] for _, tag in model.getBoundary([(1, edge)], oriented=False)]
        return (*np.min(ends, axis=0), *np.max(ends, axis=0))
    x, y, _, right, top, _ = model.getBoundingBox(1, edge)
    # OCCT adds the modelling tolerance to bounding boxes, not to curve lengths.
    return x+1e-7, y+1e-7, right-1e-7, top-1e-7


def _covers(selector, bounds):
    a, b, c, d = selector['box_m']
    x, y, right, top = bounds
    eps = 1e-10
    return a-eps <= x and b-eps <= y and c+eps >= right and d+eps >= top


def _bind(model, params, edges):
    cfg, faces, pairs = params['recipe'], params['faces'], params['pairs']
    groups = defaultdict(lambda: defaultdict(list))
    kinds = {row['zone']: row['kind'] for row in faces.values()}
    for pair in pairs.values():
        kinds[pair['zone']] = kinds[pair['shadow_zone']] = 'wall'
    hits = set()
    for edge, owners in edges.items():
        bounds = _bounds(model, edge)
        matches = []
        if len(owners) == 1:
            role, = owners
            for key, selectors in cfg['selectors'].items():
                if faces[key]['region'] != role:
                    continue
                for i, selector in enumerate(selectors):
                    if _covers(selector, bounds):
                        matches.append(key)
                        hits.add(('selectors', key, i))
            if not matches and role in cfg['remaining_walls']:
                matches.append(cfg['remaining_walls'][role])
            if len(matches) != 1:
                raise ValueError(f'ambiguous_or_missing_boundary:{role}:{bounds}:{matches}')
            groups[role][faces[matches[0]]['zone']].append(edge)
        elif len(owners) == 2:
            for key, pair in pairs.items():
                if set(owners) != {pair['region_a'], pair['region_b']}:
                    continue
                if key not in cfg['interface_selectors']:
                    matches.append(key)
                else:
                    for i, selector in enumerate(cfg['interface_selectors'][key]):
                        if _covers(selector, bounds):
                            matches.append(key)
                            hits.add(('interface_selectors', key, i))
            if len(matches) != 1:
                raise ValueError(f'ambiguous_or_missing_contact:{owners}:{bounds}:{matches}')
            pair = pairs[matches[0]]
            groups[pair['region_a']][pair['zone']].append(edge)
            groups[pair['region_b']][pair['shadow_zone']].append(edge)
        else:
            raise ValueError('non_manifold_planar_edge')
    for field in ('selectors', 'interface_selectors'):
        for key, rows in cfg[field].items():
            if any((field, key, i) not in hits for i in range(len(rows))):
                raise ValueError('unused_selector:' + key)
    if set(kinds) != {k for group in groups.values() for k in group}:
        raise ValueError('incomplete_planar_boundaries')
    return groups, kinds


def _size(gmsh, cfg):
    model = gmsh.model
    mesh = model.mesh
    size = cfg['max_size_m']
    gmsh.option.setNumber('Mesh.MeshSizeMax', size)
    if cfg['topology'] == 'quad':
        for _, edge in model.getEntities(1):
            box = _bounds(model, edge)
            axis = 0 if box[2]-box[0] > box[3]-box[1] else 1
            mesh.setTransfiniteCurve(edge, 1 + _divisions(cfg, axis, *box[axis::2]))
        for _, surface in model.getEntities(2):
            mesh.setTransfiniteSurface(surface)
            mesh.setRecombine(2, surface)
    else:
        area = math.fsum(model.occ.getMass(*f) for f in model.getEntities(2))
        if area / size**2 > cfg['max_cells']:
            raise ValueError('cell_budget_exceeded')
        gmsh.option.setNumber('Mesh.MeshSizeFromCurvature', 32)
        gmsh.option.setNumber('Mesh.MeshSizeExtendFromBoundary', 0)
        boxes = []
        for ref in cfg['refinements']:
            box = mesh.field.add('Box')
            for key, value in zip(('XMin','YMin','XMax','YMax'), ref['box_m'], strict=True):
                mesh.field.setNumber(box, key, value)
            mesh.field.setNumber(box, 'VIn', ref['size_m'])
            mesh.field.setNumber(box, 'VOut', size)
            boxes.append(box)
        if boxes:
            field = mesh.field.add('Min')
            mesh.field.setNumbers(field, 'FieldsList', boxes)
            mesh.field.setAsBackgroundMesh(field)


def _export(model, params, regions, groups, kinds, path):
    cfg = params['recipe']
    mesh = model.mesh
    total = sum(map(len, mesh.getElements(2)[1]))
    if not 0 < total <= cfg['max_cells']:
        raise ValueError(f'cell_budget_exceeded:{total}')
    tags, xyz, _ = mesh.getNodes()
    if not np.isfinite(xyz).all():
        raise ValueError('invalid_mesh_coordinates')
    points = dict(zip(map(int, tags), xyz.reshape(-1, 3)[:, :2], strict=True))
    blocks, zones, stats, lengths = [], {}, {}, {}
    nodes = cells = 0
    expected_kind = 3 if cfg['topology'] == 'quad' else 2
    for role, surfaces in regions.items():
        area = math.fsum(model.occ.getMass(*s) for s in surfaces)
        target = cfg['regions'][role].get('expected_area_m2', area)
        if not math.isclose(area, target, rel_tol=cfg['tolerance']):
            raise ValueError('region_area_constraint:' + role)
        elements = [mesh.getElements(*s) for s in surfaces]
        if any(list(types) != [expected_kind] for types, _, _ in elements):
            raise ValueError('unexpected_planar_topology:' + role)
        ids, conn = [np.concatenate([row[i][0] for row in elements]) for i in (1, 2)]
        quality = mesh.getElementQualities(ids, 'minSICN')
        if not np.isfinite(quality).all() or quality.min() < cfg['min_sicn']:
            raise ValueError('planar_quality_failed:' + role)
        interior = f'interior-{len(blocks)+1}'
        xy, types, rows = volume_block(model, points, groups[role], ([expected_kind],[ids],[conn]), interior,
                                        node_offset=nodes, cell_offset=cells)
        if interior in rows:
            kinds[interior] = 'interior'
        # Integrate the exported oriented perimeter rather than trusting requested CAD dimensions.
        signed = []
        for name, edges in groups[role].items():
            expected = math.fsum(model.occ.getMass(1, e) for e in edges)
            perimeter = 0.
            for (a, b), _, _ in rows[name]:
                p, q = xy[a-nodes-1], xy[b-nodes-1]
                perimeter += math.dist(p, q)
                signed.append((p[0]-xy[0,0])*(q[1]-xy[0,1]) - (q[0]-xy[0,0])*(p[1]-xy[0,1]))
            if not math.isclose(expected, perimeter, rel_tol=cfg['tolerance']):
                raise ValueError('boundary_length_mismatch:' + name)
            lengths[name] = dict(cad_m=expected, mesh_m=perimeter)
        measured = .5*math.fsum(signed)
        if not math.isclose(area, measured, rel_tol=cfg['tolerance']):
            raise ValueError('signed_mesh_area_mismatch:' + role)
        region = params['regions'][role]
        stats[role] = dict(**region, cell_count=len(types), area_m2=measured, cad_area_m2=area,
                           min_sicn=float(quality.min()))
        blocks.append((region['zone'], region['kind'], xy, types))
        zones.update(rows)
        nodes += len(xy)
        cells += len(types)
    if total != cells:
        raise ValueError('incomplete_planar_cells')
    write_fluent(path, blocks, zones, kinds)
    return dict(cell_count=cells, node_count=nodes, topology=cfg['topology'], coord_unit='m',
                regions=stats, boundary_lengths=lengths, zones=kinds)


def generate(params, path):
    import gmsh
    if gmsh.isInitialized():
        raise ValueError('gmsh_session_already_owned')
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.option.setNumber('General.NumThreads', 1)
        gmsh.model.add('planar')
        regions, edges = _assemble(gmsh.model, params['recipe'])
        groups, kinds = _bind(gmsh.model, params, edges)
        _size(gmsh, params['recipe'])
        gmsh.model.mesh.generate(2)
        return dict(version=gmsh.__version__, **_export(gmsh.model, params, regions, groups, kinds, path))
    finally:
        gmsh.finalize()


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    result = generate(json.loads(args.job.read_bytes()), args.out.parent/'planar.msh')
    args.out.write_text(json.dumps(result, allow_nan=False), encoding='utf-8')
