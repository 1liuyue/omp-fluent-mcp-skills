"""STEP walls → conformal inward prism stack and capped HXT core → Fluent ASCII."""
from collections import defaultdict
import math
from pathlib import Path

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


# Positive Gmsh cells, wound into the first Fluent owner (c0).
_FACES = {
    4: ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0)),
    6: ((0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)),
    7: ((0, 1, 2, 3), (0, 4, 1), (1, 4, 2), (2, 4, 3), (3, 4, 0)),
}
_EDGES = {2: ((0, 1), (1, 2), (2, 0)), 3: ((0, 1), (1, 2), (2, 3), (3, 0))}
_FLUENT_CELL_CODES = {2: 1, 3: 3, 4: 2, 6: 6, 7: 5}
FLUENT_FACE_CODES = {
    'wall': 3,
    'pressure-inlet': 4,
    'pressure-outlet': 5,
    'symmetry': 7,
    'pressure-far-field': 9,
    'velocity-inlet': 10,
    'mass-flow-inlet': 20,
    'axis': 37,
    'interior': 2,
}


def _edges(model, tag):
    return {int(t) for _, t in model.getBoundary([(2, tag)], oriented=False)}


def _bind_shell(model, params):
    # Record the actual rim before removing each lid. Coplanar ports can have
    # identical areas and normals, and every port also has a strip of prisms.
    available = {t: (model.occ.getCenterOfMass(2, t), model.occ.getMass(2, t))
                 for _, t in model.getEntities(2)}
    ports, walls = {}, defaultdict(list)
    remaining = params['recipe']['remaining_wall']
    for role, faces in params['cad']['roles'].items():
        if role == remaining:
            continue
        for face in faces:
            matches = [t for t, (center, area) in available.items()
                       if math.dist(center, face['centroid_m']) < 1e-7
                       and math.isclose(area, face['area_m2'], rel_tol=1e-6)]
            if len(matches) != 1:
                raise ValueError('non_unique_OCC_cap')
            tag = matches[0]
            del available[tag]
            if params['kinds'][role] == 'wall':
                walls[role].append(tag)
                continue
            if not face['planar'] or face['loops'] != 1:
                raise ValueError('Gmsh caps require simple planar openings')
            ports[tag] = (role, face, _edges(model, tag))
    walls[remaining].extend(available)
    return ports, walls


def transition_width(ball, max_size):
    return min(ball['radius_m'] / 2, 3 * max(0., max_size - ball['size_m']))


def _sizing(gmsh, cfg, ports):
    m = gmsh.model
    fields = []
    # Estimate a multiple of eight for the rim. The inscribed polygon retains
    # (n/2pi)*sin(2pi/n) of the area. Check actual port areas after meshing.
    n_min = math.pi / math.sqrt(0.75 * cfg['tolerance'])
    segments = cfg.get('rim_segments', 8 * math.ceil(n_min / 8))
    circles = {edge for _, _, rim in ports.values() for edge in rim
               if m.getType(1, edge) == 'Circle' and not m.getBoundary([(1, edge)])}
    gmsh.option.setNumber('Mesh.MeshSizeExtendFromBoundary', 0)
    for _, tag in m.getEntities(2):
        if m.getType(2, tag) == 'Plane':
            m.mesh.setAlgorithm(2, tag, 8)  # frontal triangles on the coarse planar walls
        if m.getType(2, tag) != 'Cylinder':
            continue
        port_edges = circles & set(_edges(m, tag))
        if not port_edges:
            continue
        circumference = m.occ.getMass(1, min(port_edges))
        if 'rim_segments' not in cfg and circumference >= segments * cfg['max_size_m']:
            continue
        for edge in port_edges:
            m.mesh.setTransfiniteCurve(edge, segments + 1)
        # Target cylinder edge length ~ port radius. Restrict to the side
        # wall and its axial seam; port circles keep their exact transfinite
        # rim so area accuracy and wall triangulation don't fight.
        radius = circumference / (2 * math.pi)
        size = min(cfg['max_size_m'], max(cfg['min_size_m'], radius))
        value = m.mesh.field.add('MathEval')
        m.mesh.field.setString(value, 'F', str(size))
        local = m.mesh.field.add('Restrict')
        m.mesh.field.setNumber(local, 'InField', value)
        m.mesh.field.setNumbers(local, 'SurfacesList', [tag])
        seam = [t for _, t in m.getBoundary([(2, tag)], combined=False, oriented=False)
                if m.getType(1, t) == 'Line']
        m.mesh.field.setNumbers(local, 'CurvesList', seam)
        fields.append(local)
    for box in cfg['refinements']:
        tag = m.mesh.field.add('Ball')
        fields.append(tag)
        for key, value in zip(('XCenter', 'YCenter', 'ZCenter', 'Radius', 'VIn', 'VOut'),
                              (*box['center_m'], box['radius_m'], box['size_m'], cfg['max_size_m']), strict=True):
            m.mesh.field.setNumber(tag, key, value)
        # An abrupt jump at the sphere can leave long, flat tetrahedra.
        m.mesh.field.setNumber(tag, 'Thickness', transition_width(box, cfg['max_size_m']))
    if fields:
        tag = m.mesh.field.add('Min')
        m.mesh.field.setNumbers(tag, 'FieldsList', fields)
        m.mesh.field.setAsBackgroundMesh(tag)
    return fields


def _rim_transition(rim, size, maximum):
    """Grade dense round lids without extending a thin slot across its long axis."""
    if len(rim) < 8 or maximum <= 1.5*size:
        return None
    center = rim.mean(axis=0)
    radii = np.linalg.norm(rim-center, axis=1)
    radius = float(radii.max())
    if not np.isfinite(radii).all():
        raise ValueError('invalid_cap_rim')
    if radii.min() <= 0 or radius > 1.05*radii.min():
        return None
    return dict(XCenter=center[0], YCenter=center[1], ZCenter=center[2], Radius=radius,
                VIn=size, VOut=maximum, Thickness=3*(maximum-size))


def _size_caps(m, caps, cfg, fields):
    ids, xyz, _ = m.mesh.getNodes()
    points = np.empty((int(ids.max()) + 1, 3))
    points[ids] = xyz.reshape(-1, 3)
    sizes = []
    for cap in caps:
        edges = _edges(m, cap)
        lines = np.concatenate([m.mesh.getElementsByType(1, e)[1] for e in edges]).reshape(-1, 2)
        if len(lines) < 3:
            raise ValueError('missing_cap_rim')
        step = np.linalg.norm(points[lines[:, 0]] - points[lines[:, 1]], axis=1).mean()
        size = float(np.clip(step, cfg['min_size_m'], cfg['max_size_m']))
        sizes.append(size)
        value = m.mesh.field.add('MathEval')
        m.mesh.field.setString(value, 'F', str(size))
        local = m.mesh.field.add('Restrict')
        m.mesh.field.setNumber(local, 'InField', value)
        m.mesh.field.setNumbers(local, 'SurfacesList', [cap])
        m.mesh.field.setNumber(local, 'IncludeBoundary', 0)
        m.mesh.field.setNumber(local, 'IncludeEmbedded', 0)
        fields.append(local)
        # Continue the size of a dense circular rim into the HXT volume.
        # Reconstructed lids are discrete surfaces, so use their actual ring
        # nodes rather than distances to an OCC surface that no longer exists.
        ramp = _rim_transition(points[np.unique(lines)], size, cfg['max_size_m'])
        if ramp is not None:
            local = m.mesh.field.add('Ball')
            for key, v in ramp.items():
                m.mesh.field.setNumber(local, key, v)
            fields.append(local)
    tag = m.mesh.field.add('Min')
    m.mesh.field.setNumbers(tag, 'FieldsList', fields)
    m.mesh.field.setAsBackgroundMesh(tag)
    return sizes


def _boundary_groups(model, walls, ports, caps):
    exterior = {t for _, t in model.getBoundary(model.getEntities(3), oriented=False)}
    strips = {t: _edges(model, t) for t in exterior.difference(caps).difference(
        t for tags in walls.values() for t in tags)}
    cap_edges = {t: _edges(model, t) for t in caps}
    groups = defaultdict(list, walls)
    cap_normals = {}
    for role, face, rim in ports.values():
        band = [t for t, edges in strips.items() if edges & rim]
        inner = set().union(*(strips.pop(t) for t in band)) - rim
        matches = [t for t, edges in cap_edges.items() if edges and edges <= inner]
        if len(matches) != 1:
            raise ValueError(f'unmatched_opening_loop:{role}')
        cap = matches[0]
        del cap_edges[cap]
        groups[role].extend([*band, cap])
        # The discrete wall normals can move the inner ring axially. Constrain
        # only its topologically identified port, in both exported formats.
        normal = np.asarray(face['outward_normal'])
        cap_normals[cap] = normal
        for tag in [*band, cap]:
            ids, coords, _ = model.mesh.getNodes(2, tag, includeBoundary=True, returnParametricCoord=False)
            xyz = coords.reshape(-1, 3)
            shift = (xyz - face['centroid_m']) @ normal
            for i in np.flatnonzero(abs(shift) > 1e-12):
                model.mesh.setNode(ids[i], xyz[i] - shift[i] * normal, [])
    if strips or cap_edges:
        raise ValueError('incomplete_exterior_surface_coverage')
    return groups, cap_normals


def volume_block(model, points, physical, elements, interior, *, node_offset=0, cell_offset=0):
    """Number each block independently, even where OCC shares surface triangles."""
    nodes, types, faces = {}, [], {}
    dimension = len(next(iter(points.values())))
    facets = _EDGES if dimension == 2 else _FACES
    for kind, ids, conn in zip(*elements, strict=True):
        kind = int(kind)
        if kind not in facets:
            raise ValueError(f'unsupported_element_type:{kind}')
        det = model.mesh.getElementQualities(ids, 'minDetJac')
        if not np.isfinite(det).all() or np.any(det <= 0):
            raise ValueError(f'invalid_cell_jacobian:{kind}')
        for row in conn.reshape(len(ids), -1):
            idx = [nodes.setdefault(int(t), node_offset + len(nodes) + 1) for t in row]
            types.append(_FLUENT_CELL_CODES[kind])
            for local in facets[kind]:
                ring = tuple(idx[j] for j in local)
                key = tuple(sorted(ring))
                if key in faces:
                    if faces[key][2] or (dimension == 2 and faces[key][0] != ring[::-1]):
                        raise ValueError('non_manifold_mesh')
                    faces[key][2] = len(types)
                else:
                    faces[key] = [ring, len(types), 0]

    xyz = np.asarray([points[tag] for tag in nodes])
    groups = defaultdict(list)
    for name, surfaces in physical.items():
        for tag in surfaces:
            for _, ids, conn in zip(*model.mesh.getElements(dimension - 1, tag), strict=True):
                for row in conn.reshape(len(ids), -1):
                    key = tuple(sorted(nodes[int(t)] for t in row))
                    entry = faces.pop(key, None)
                    if not entry or entry[2]:
                        raise ValueError('unresolved_external_facet')
                    groups[name].append(entry)
        if not groups[name]:
            raise ValueError(f'empty_boundary_zone:{name}')
    if any(not c1 for _, _, c1 in faces.values()):
        raise ValueError('incomplete_exterior_surface_coverage')
    if faces:
        groups[interior] = faces.values()
    adj = np.fromiter(((c0 - 1, c1 - 1) for _, c0, c1 in faces.values()),
                      dtype=np.dtype((np.int32, 2)), count=len(faces))
    graph = coo_matrix((np.ones(len(adj), bool), (adj[:, 0], adj[:, 1])), shape=(len(types), len(types)))
    components = connected_components(graph, directed=False, return_labels=False)
    if components != 1:
        raise ValueError(f'disconnected_fluid_regions:{components}')
    if cell_offset:
        for rows in groups.values():
            for entry in rows:
                entry[1] += cell_offset
                if entry[2]:
                    entry[2] += cell_offset
    return xyz, types, groups


def write_fluent(path, blocks, groups, conditions):
    if groups.keys() != conditions.keys():
        raise ValueError('incomplete_face_zone_assignment')
    dim = blocks[0][2].shape[1]
    if dim not in (2, 3) or any(xyz.shape[1] != dim for _, _, xyz, _ in blocks):
        raise ValueError('inconsistent_mesh_dimensions')
    node_count = sum(len(xyz) for _, _, xyz, _ in blocks)
    cell_count = sum(len(types) for _, _, _, types in blocks)
    with path.open('x', encoding='ascii') as stream:
        def emit(text):
            stream.write(text + '\n')
        face_count = sum(map(len, groups.values()))
        emit(f'(2 {dim})\n(10 (0 1 {node_count:x} 0 {dim}))\n(12 (0 1 {cell_count:x} 0 0))\n(13 (0 1 {face_count:x} 0 0))')
        emit(f'(10 (1 1 {node_count:x} 1 {dim}) (')
        for _, _, xyz, _ in blocks:
            np.savetxt(stream, xyz, fmt='%.15g')
        emit('))')
        first = 1
        labels = []
        for zone_id, (name, kind, _, types) in enumerate(blocks, 16):
            last = first + len(types) - 1
            code = {'fluid': 1, 'solid': 17}[kind]
            emit(f'(12 ({zone_id:x} {first:x} {last:x} {code:x} 0) (')
            emit(' '.join(map(str, types)))
            emit('))')
            labels.append(f'(45 ({zone_id} {kind} {name})())')
            first = last + 1
        first = 1
        for zone_id, (name, kind) in enumerate(conditions.items(), 16 + len(blocks)):
            last = first + len(groups[name]) - 1
            emit(f'(13 ({zone_id:x} {first:x} {last:x} {FLUENT_FACE_CODES[kind]:x} 0) (')
            for ring, c0, c1 in groups[name]:
                emit(' '.join(f'{v:x}' for v in (len(ring), *ring, c0, c1)))
            emit('))')
            labels.append(f'(45 ({zone_id} {kind} {name})())')
            first = last + 1
        emit('\n'.join(labels))


def _write_volume(model, params, path, physical, elements):
    tags, coords, _ = model.mesh.getNodes()
    points = dict(zip(map(int, tags), coords.reshape(-1, 3), strict=True))
    surfaces = {name: physical[role] for role, name in params['zones'].items()}
    xyz, types, groups = volume_block(model, points, surfaces, elements, 'interior')
    for name, tags in surfaces.items():
        model.addPhysicalGroup(2, sorted(tags), name=name)
    model.addPhysicalGroup(3, [t for _, t in model.getEntities(3)], name=params['region'])
    conditions = {params['zones'][k]: v for k, v in params['kinds'].items()}
    write_fluent(path, [(params['region'], 'fluid', xyz, types)], groups, {'interior': 'interior', **conditions})
    controls = []
    for box in params['recipe']['refinements']:
        inside = np.linalg.norm(xyz - box['center_m'], axis=1) <= box['radius_m']
        if not inside.any():
            raise ValueError('uncovered_refinement')
        controls.append(dict(**box, nodes=int(inside.sum()),
                             transition_m=transition_width(box, params['recipe']['max_size_m'])))
    return dict(components=1, physical_groups={k: sorted(v) for k, v in physical.items()}, refinements=controls)


def generate_volume(params, path: Path):
    import gmsh
    if gmsh.isInitialized():
        raise ValueError('gmsh_session_already_owned')
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        cfg = params['recipe']
        m = gmsh.model
        m.add('fluid-domain')
        for key, value in {'General.Terminal': 0, 'General.NumThreads': 1, 'Geometry.ExtrudeReturnLateralEntities': 0,
                           'Mesh.MeshSizeMin': cfg['min_size_m'], 'Mesh.MeshSizeMax': cfg['max_size_m'],
                           'Mesh.Algorithm3D': 10}.items():
            gmsh.option.setNumber(key, value)
        gmsh.option.setString('Geometry.OCCTargetUnit', 'M')
        solids = m.occ.importShapes(params['source_path'])
        m.occ.synchronize()
        if len(solids) != 1 or solids[0][0] != 3:
            raise ValueError('expected_one_OCC_volume')
        ports, walls = _bind_shell(m, params)
        m.occ.remove(solids)
        m.occ.remove([(2, t) for t in ports])
        m.occ.synchronize()
        fields = _sizing(gmsh, cfg, ports)
        # Unlike occ.offset, geo.extrudeBoundaryLayer takes cumulative distances
        # in model units. Its top faces are the shared boundary of the HXT core.
        offsets = np.cumsum(cfg['first_height_m'] * cfg['growth'] ** np.arange(cfg['layers']))
        entities = m.geo.extrudeBoundaryLayer(m.getEntities(2), [1] * len(offsets), -offsets, True)
        top = [e for e in entities if e[0] == 2]
        m.geo.synchronize()
        loops = m.geo.addCurveLoops([t for _, t in m.getBoundary(top)])
        if len(loops) != len(ports):
            raise ValueError('unmatched_opening_loops')
        caps = [m.geo.addPlaneSurface([loop]) for loop in loops]
        core = m.geo.addVolume([m.geo.addSurfaceLoop([t for _, t in top] + caps)])
        m.geo.synchronize()
        # New lids did not exist when _sizing selected the planar triangulator.
        checks = {}
        if not cfg.get('normal_offsets'):
            for cap in caps:
                m.mesh.setAlgorithm(2, cap, 8)
            gmsh.option.setNumber('Mesh.RecombineAll', 0)
            m.mesh.generate(2)
            checks['cap_sizes_m'] = _size_caps(m, caps, cfg, fields)
            # Regenerate the entire conformal shell together with the new lids.
            m.mesh.clear()
        m.mesh.generate(3)
        if any(set(m.mesh.getElementTypes(2, cap)) != {2} for cap in caps):
            raise ValueError('expected_triangular_cap')
        rims = {}
        if 'rim_segments' in cfg:
            for role, _, edges in ports.values():
                count = sum(len(ids) for edge in edges for ids in m.mesh.getElements(1, edge)[1])
                if count != cfg['rim_segments']:
                    raise ValueError('rim_segment_count_mismatch')
                rims[role] = count
        elements = m.mesh.getElements(3)
        counts = {int(k): len(ids) for k, ids in zip(*elements[:2], strict=True)}
        total = sum(counts.values())
        # max_cells is the solver budget, enforced on the converted volume
        # mesh. Cap intermediate tet+prism count only to bound generation RAM.
        if total > 8 * cfg['max_cells']:
            raise ValueError(f"intermediate_mesh_limit:{total}>{8 * cfg['max_cells']}")
        if not counts.get(6) or not counts.get(4):
            raise ValueError('missing_prisms_or_HXT_core')
        physical, cap_normals = _boundary_groups(m, walls, ports, caps)
        if rims:
            checks['rim_counts'] = rims
        if cfg.get('normal_offsets'):
            from omp_platform.meshing.prism_depth import fit_prism_layers
            fit_prism_layers(m, walls, ports, offsets)
        from omp_platform.meshing.tetra_quality import improve_core
        limit = max(250, counts[4] // 200)
        movable = cap_normals if cfg.get('normal_offsets') else {}
        checks['core_quality'] = improve_core(m, movable, physical, max_moves=limit)
        from omp_platform.meshing.tetra_cavity import repair_mesh, search_target
        if checks['core_quality']['min_after'] < search_target(checks['core_quality']):
            changes = repair_mesh(m.mesh, core, checks['core_quality'], limit)
            checks['core_repair'] = changes
            previous = {int(k): conn for k, conn in zip(elements[0],elements[2],strict=True) if k != 4}
            elements = m.mesh.getElements(3)
            counts[4] += changes['cell_delta']
            actual = {int(k):len(ids) for k,ids in zip(*elements[:2],strict=True)}
            if (actual != counts or any(not np.array_equal(previous[int(k)],conn)
                                        for k,conn in zip(elements[0],elements[2],strict=True) if k != 4)):
                raise ValueError('repaired_cell_count_or_prism_mismatch')
            if sum(counts.values()) > 8 * cfg['max_cells']:
                raise ValueError('repaired_intermediate_mesh_limit')
        result = _write_volume(m, params, path, physical, elements)
        gmsh.write(str(path.with_suffix('.msh2')))
        return dict(result, **checks, version=gmsh.__version__, layer_offsets_m=offsets.tolist(),
                    tets=counts[4], prisms=counts[6], pyramids=counts.get(7, 0))
    finally:
        gmsh.finalize()


if __name__ == '__main__':
    import argparse
    import json
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    data = generate_volume(json.loads(args.job.read_bytes()), args.out.parent / 'hybrid.msh')
    args.out.write_text(json.dumps(data, allow_nan=False), encoding='utf-8')
