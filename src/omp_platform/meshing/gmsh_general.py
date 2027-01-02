"""In-memory straight-edged domains in SI. Even nesting depths are material.

Loop vertices explicitly repeat the first point. For 3D, each Shell supplies
named planar face polygons (implicit closing edge). OCC fragments preserve
the names on both sides of a shared face. No current model is ever borrowed.
"""

from __future__ import annotations

import math
import threading
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations, pairwise

import numpy as np

from ..ir.mesh_intent import LocalSizing, Sphere
from ..verdicts import Verdict
from .intent_compiler import MeshError

_LOCK = threading.Lock()


@dataclass(frozen=True)
class Loop:
    zone: str
    points: tuple[tuple[float, float], ...]
    edges: tuple[str, ...]


@dataclass(frozen=True)
class Shell:
    zone: str
    faces: tuple[tuple[str, tuple[tuple[float, float, float], ...]], ...]


@dataclass(frozen=True)
class GeneralMesh:
    dimension: int
    nodes: dict
    cells: dict
    boundaries: dict
    interfaces: dict
    measures: dict

    @property
    def measure(self):
        return math.fsum(self.measures.values())


@dataclass(frozen=True)
class _GapMesh(GeneralMesh):
    gap_diagnostics: dict


def _orient(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def _inside(p, loop):
    crossings = 0
    for a, b in zip(loop.points, loop.points[1:]):
        if (a[1] > p[1]) != (b[1] > p[1]):
            crossings += (_orient(a, b, p) > 0) == (b[1] > a[1])
    return crossings % 2


def _rings(loops):
    segments = []
    areas = []
    for i, loop in enumerate(loops):
        pts = loop.points
        n = len(pts) - 1
        if (
            n < 3
            or pts[0] != pts[-1]
            or n != len(loop.edges)
            or any(len(p) != 2 or not all(map(math.isfinite, p)) for p in pts)
        ):
            raise MeshError("MESH_INVALID_LOOP")
        area = math.fsum(_orient(pts[0], a, b) for a, b in pairwise(pts)) / 2
        if not math.isfinite(area) or not area:
            raise MeshError("MESH_INVALID_LOOP")
        areas.append(area)
        for j, (a, b) in enumerate(pairwise(pts)):
            c = pts[(j + 2) % n]
            if a == b or (_orient(a, b, c) == 0 and sum((u - v) * (w - v) for u, v, w in zip(a, b, c)) > 0):
                raise MeshError("MESH_INVALID_LOOP")
            segments.append((i, j, a, b))
    for (i, j, a, b), (k, m, c, d) in combinations(segments, 2):
        if i == k and m - j in (1, len(loops[i].edges) - 1):
            continue
        if any(max(u, v) < min(x, y) or max(x, y) < min(u, v) for u, v, x, y in zip(a, b, c, d)):
            continue
        if _orient(a, b, c) * _orient(a, b, d) <= 0 and _orient(c, d, a) * _orient(c, d, b) <= 0:
            raise MeshError("MESH_INVALID_LOOP")
    parents = [
        {j for j, outer in enumerate(loops) if i != j and _inside(r.points[0], outer)}
        for i, r in enumerate(loops)
    ]
    return areas, parents


def _planar(model, loops):
    areas, parents = _rings(loops)
    occ = model.occ
    wires, zones, expected = [], {}, {}
    names = defaultdict(set)
    for loop, area in zip(loops, areas):
        pts = [occ.addPoint(x, y, 0.0) for x, y in loop.points[:-1]]
        lines = [occ.addLine(a, b) for a, b in zip(pts, pts[1:] + pts[:1])]
        for name, tag in zip(loop.edges, lines):
            names[name].add(tag)
        wires.append(occ.addCurveLoop(lines if area > 0 else [-e for e in reversed(lines)]))
    for i, ring in enumerate(loops):
        if len(parents[i]) % 2:
            continue
        holes = [j for j, p in enumerate(parents) if p == parents[i] | {i}]
        surface = occ.addPlaneSurface([wires[i]] + [wires[j] for j in holes])
        zones[surface] = ring.zone
        expected[surface] = abs(areas[i]) - sum(abs(areas[j]) for j in holes)
    occ.synchronize()
    return zones, names, expected


def _solid(occ, shell):
    vertices, lines = {}, {}
    counts = defaultdict(int)
    surfaces = {}
    for name, face in shell.faces:
        if len(face) < 3 or len(set(face)) != len(face):
            raise MeshError("MESH_INVALID_LOOP")
        wire = []
        for p in face:
            if len(p) != 3 or not all(map(math.isfinite, p)):
                raise MeshError("MESH_DIMENSION_MISMATCH")
            if p not in vertices:
                vertices[p] = occ.addPoint(*p)
        for a, b in zip(face, face[1:] + face[:1]):
            u, v = vertices[a], vertices[b]
            key = min(u, v), max(u, v)
            if key not in lines:
                lines[key] = occ.addLine(*key)
            counts[key] += 1
            wire.append(lines[key] if u < v else -lines[key])
        surfaces[occ.addPlaneSurface([occ.addCurveLoop(wire)])] = name
    if len(surfaces) < 4 or set(counts.values()) != {2}:
        raise MeshError("MESH_DIMENSION_MISMATCH")
    volume = occ.addVolume([occ.addSurfaceLoop(list(surfaces))])
    return volume, surfaces


def _spatial(model, shells):
    occ = model.occ
    solids, faces = [], {}
    for shell in shells:
        vol, labels = _solid(occ, shell)
        solids.append((3, vol))
        faces.update(labels)
    masses = [occ.getMass(*s) for s in solids]
    names = defaultdict(set)
    # Include the faces as tools to get per-label provenance even for partial interfaces.
    tools = [(2, f) for f in faces]
    _, history = occ.fragment(solids, tools)
    for label, parts in zip(faces.values(), history[len(solids) :], strict=True):
        names[label].update(tag for dim, tag in parts if dim == 2)
    sets = [{t for d, t in parts if d == 3} for parts in history[: len(solids)]]
    for a, b in combinations(sets, 2):
        if a & b and not (a < b or b < a):
            raise MeshError("MESH_OVERLAPPING_REGIONS")
    zones, expected = {}, {}
    for i, parts in enumerate(sets):
        children = [j for j, s in enumerate(sets) if s < parts and not any(s < mid < parts for mid in sets)]
        own = parts.difference(*(sets[j] for j in children))
        if len(own) != 1:
            raise MeshError("MESH_REGION_DRIFT")
        (tag,) = own
        if sum(parts < parent for parent in sets) % 2:
            occ.remove([(3, tag)], recursive=True)
        else:
            zones[tag] = shells[i].zone
            expected[tag] = masses[i] - sum(masses[j] for j in children)
    occ.synchronize()
    return zones, names, expected


def _elements(mesh, dim, tag):
    kinds, _, blocks = mesh.getElements(dim, tag)
    if list(kinds) != [{1: 1, 2: 2, 3: 4}[dim]]:
        raise MeshError("MESH_ELEMENT_MISMATCH")
    return tuple(tuple(map(int, row)) for row in blocks[0].reshape(-1, dim + 1))


def _measure(nodes, cells, dim, loops):
    xyz = np.array([[nodes[n] for n in c] for c in cells])
    signed = np.linalg.det(xyz[:, 1:] - xyz[:, :1]) / math.factorial(dim)
    if not len(cells) or not np.isfinite(signed).all() or signed.min() <= 0:
        raise MeshError("MESH_NON_POSITIVE_CELL")
    if dim == 2 and loops:
        for p in xyz.mean(axis=1):
            if sum(_inside(p, r) for r in loops) % 2 != 1:
                raise MeshError("MESH_CELL_IN_VOID")
    return float(signed.sum())


def _audit(model, dim, zones, names, expected, loops):
    mesh = model.mesh
    tags, coords, _ = mesh.getNodes()
    nodes = {int(n): tuple(map(float, p[:dim])) for n, p in zip(tags, coords.reshape(-1, 3))}
    groups = {
        (d, model.getPhysicalName(d, g)): set(map(int, model.getEntitiesForPhysicalGroup(d, g)))
        for d, g in model.getPhysicalGroups()
    }
    if (
        model.getDimension() != dim
        or set(zones) != {t for _, t in model.getEntities(dim)}
        or groups != {(dim, z): {t} for t, z in zones.items()} | {(dim - 1, k): v for k, v in names.items()}
    ):
        raise MeshError("MESH_REGION_DRIFT")
    cells, measures = {}, {}
    facets = defaultdict(list)
    for tag, zone in zones.items():
        cells[zone] = _elements(mesh, dim, tag)
        measures[zone] = _measure(nodes, cells[zone], dim, loops)
        if not math.isclose(measures[zone], expected[tag], rel_tol=1e-7):
            raise MeshError("MESH_MEASURE_MISMATCH")
        for cell in cells[zone]:
            for f in combinations(sorted(cell), dim):
                facets[f].append(zone)
    if any(len(v) > 2 for v in facets.values()):
        raise MeshError("MESH_NON_MANIFOLD")
    exposed = {f: sorted(v) for f, v in facets.items() if len(v) == 1 or v[0] != v[1]}
    parts, interfaces = {}, defaultdict(list)
    for _, tag in model.getEntities(dim - 1):
        adjacent = sorted(zones[t] for t in model.getAdjacencies(dim - 1, tag)[0])
        parts[tag] = _elements(mesh, dim - 1, tag)
        for face in parts[tag]:
            if not adjacent or exposed.pop(tuple(sorted(face)), None) != adjacent:
                raise MeshError("MESH_INTERFACE_MISMATCH")
        if len(adjacent) == 2:
            interfaces[tuple(adjacent)].extend(parts[tag])
    if exposed or set(parts) != set().union(*names.values()):
        raise MeshError("MESH_MISSING_BOUNDARY")
    boundaries = {name: tuple(f for t in sorted(tags) for f in parts[t]) for name, tags in names.items()}
    return GeneralMesh(dim, nodes, cells, boundaries, {k: tuple(v) for k, v in interfaces.items()}, measures)


def _step_domain(gmsh, path, dimension, region):
    """Import one straight-sided STEP domain. Preserve OCC boundary identifiers."""
    gmsh.option.setString("Geometry.OCCTargetUnit", "M")
    model = gmsh.model
    model.occ.importShapes(str(path), format="step")
    model.occ.synchronize()
    bodies = model.getEntities(dimension)
    if (model.getDimension() != dimension or len(bodies) != 1
            or any(model.getType(*edge) != "Line" for edge in model.getEntities(1))
            or any(model.getType(*face) != "Plane" for face in model.getEntities(2))):
        raise MeshError("MESH_UNSUPPORTED_STEP_DOMAIN")
    if dimension == 2 and any(abs(model.getValue(0, tag, [])[2]) > 1e-10 for _, tag in model.getEntities(0)):
        raise MeshError("MESH_NON_XY_PLANE")
    _, tag = bodies[0]
    names = {f"boundary-{t}": {t} for _, t in model.getBoundary(bodies, oriented=False)}
    return {tag: region}, names, {tag: model.occ.getMass(dimension, tag)}


def _spheres(local, minimum, maximum):
    if not isinstance(local, (list, tuple)):
        raise MeshError("MESH_INVALID_LOCAL_SIZING")
    if local and minimum is None:
        raise MeshError("MESH_INVALID_SIZE")
    controls = []
    for item in local:
        # Even a validated instance may have been mutated (including its center list).
        if isinstance(item, LocalSizing):
            item = item.model_dump(warnings=False)
        elif isinstance(item, dict) and isinstance(item.get("target"), Sphere):
            item = dict(item, target=item["target"].model_dump(warnings=False))
        # NumPy booleans implement __float__ even under strict Pydantic validation.
        if isinstance(item, dict) and isinstance(target := item.get("target"), dict):
            center = target.get("center_m")
            values = [item.get("size_m"), target.get("radius_m")]
            if isinstance(center, list):
                values.extend(center)
            if any(isinstance(value, (bool, np.bool_)) for value in values):
                raise MeshError("MESH_INVALID_LOCAL_SIZING")
        try:
            control = LocalSizing.model_validate(item)
        except ValueError as exc:
            raise MeshError("MESH_INVALID_LOCAL_SIZING") from exc
        if control.target.kind != "sphere":
            raise MeshError("unsupported_general_mesh_controls")
        if not minimum <= control.size_m < maximum:
            raise MeshError("MESH_INVALID_SIZE")
        controls.append(control)
    return controls


def _background(gmsh, controls, maximum):
    field = gmsh.model.mesh.field
    balls = []
    for control in controls:
        ball = field.add("Ball")
        radius = control.target.radius_m
        for axis, value in zip("XYZ", control.target.center_m, strict=True):
            field.setNumber(ball, axis + "Center", value)
        field.setNumber(ball, "Radius", radius)
        field.setNumber(ball, "VIn", control.size_m)
        field.setNumber(ball, "VOut", maximum)
        field.setNumber(ball, "Thickness", min(radius / 2, 3 * (maximum - control.size_m)))
        balls.append(ball)
    background = field.add("Min")
    field.setNumbers(background, "FieldsList", balls)
    field.setAsBackgroundMesh(background)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)


def _exact_coverage(vertices, candidates, target):
    # Compare squared distances multiplied by the vertex count squared.
    # Rebuild each centroid from its nodes, before any floating-point sums.
    count = vertices.shape[1]
    center = [count * Fraction(x) for x in target.center_m]
    limit = (count * Fraction(target.radius_m)) ** 2
    if vertices.shape[2] == 2:
        limit -= center.pop() ** 2  # XY plane
    for i in candidates:
        delta = (sum(map(Fraction, axis)) - c for axis, c in zip(vertices[i].T, center, strict=True))
        if sum(x * x for x in delta) <= limit:
            return True
    return False


def _check_coverage(mesh, controls):
    # Only retained cells count. Overlapping controls can share the same witness.
    vertices = np.array([[mesh.nodes[n] for n in cell]
                         for cells in mesh.cells.values() for cell in cells])
    scale = max(abs(vertices.min()), abs(vertices.max()))
    with np.errstate(over="ignore", invalid="ignore"):
        centers = vertices.mean(axis=1)
    if mesh.dimension == 2:
        centers = np.column_stack((centers, np.zeros(len(centers))))
    for control in controls:
        target = control.target
        if mesh.dimension == 2 and abs(target.center_m[2]) >= target.radius_m:
            raise MeshError("MESH_LOCAL_SIZING_UNCOVERED")
        # Allow for up to four vertices per mean, subtraction and two hypot
        # steps at the input scale. This band selects exact checks, never hits.
        band = 16 * math.ulp(max(scale, target.radius_m, *map(abs, target.center_m)))
        with np.errstate(over="ignore", invalid="ignore"):
            gap = np.hypot.reduce(centers - target.center_m, axis=1) - target.radius_m
        if np.any(gap < -band):
            continue
        candidates = np.flatnonzero((gap <= band) | ~np.isfinite(gap))
        if not _exact_coverage(vertices, candidates, target):
            raise MeshError("MESH_LOCAL_SIZING_UNCOVERED")


def generate_mesh(*, dimension: int, size_m: float, loops=(), shells=(), step_path=None,
                  region="domain", min_size_m=None, local=(), cells_per_gap=None) -> GeneralMesh:
    """Generate and independently check linear triangles or tetrahedra."""
    return _generate_mesh(dimension=dimension, size_m=size_m, loops=loops, shells=shells,
                          step_path=step_path, region=region, min_size_m=min_size_m,
                          local=local, cells_per_gap=cells_per_gap)


def _generate_mesh(*, dimension, size_m, loops, shells, step_path, region, min_size_m,
                   local, cells_per_gap, request_text=None):
    if (
        type(dimension) is not int
        or dimension not in (2, 3)
        or bool(loops) != (dimension == 2 and step_path is None)
        or bool(shells) != (dimension == 3 and step_path is None)
    ):
        raise MeshError("MESH_DIMENSION_MISMATCH")
    if type(size_m) not in (float, int) or not 0 < size_m < math.inf:
        raise MeshError("MESH_INVALID_SIZE")
    if min_size_m is not None and (type(min_size_m) not in (float, int) or not 0 < min_size_m <= size_m):
        raise MeshError("MESH_INVALID_SIZE")
    if cells_per_gap is not None:
        if (dimension != 2 or step_path is not None or not isinstance(local, (tuple, list)) or local):
            raise MeshError("unsupported_general_mesh_controls")
        if type(cells_per_gap) is not int or cells_per_gap <= 0 or min_size_m is None:
            raise MeshError("MESH_INVALID_GAP_SIZING")
        try:
            if not math.isfinite(3.*size_m):
                raise MeshError("MESH_INVALID_SIZE")
            return _generate_gaps(loops, min_size_m, size_m, cells_per_gap, request_text)
        except ArithmeticError as exc:
            raise MeshError("MESH_GAP_BUDGET") from exc
    controls = _spheres(local, min_size_m, size_m)
    return _generate(dimension, loops, shells, step_path, region, min_size_m, size_m, controls)


def _generate(dimension, loops, shells, step_path, region, min_size_m, size_m, controls,
              fields=(), limit=None):
    import gmsh

    with _LOCK:
        if gmsh.isInitialized():
            raise MeshError("MESH_SESSION_BUSY")
        gmsh.initialize(readConfigFiles=False, interruptible=False)
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.option.setNumber("General.NumThreads", 1)
            model = gmsh.model
            model.add("domain")
            if min_size_m is not None:
                gmsh.option.setNumber("Mesh.MeshSizeMin", min_size_m)
            gmsh.option.setNumber("Mesh.MeshSizeMax", size_m)
            if step_path is not None:
                zones, names, expected = _step_domain(gmsh, step_path, dimension, region)
            else:
                zones, names, expected = _planar(model, loops) if dimension == 2 else _spatial(model, shells)
            if (
                not zones
                or len(set(zones.values())) != len(zones)
                or not all(names.values())
                or not all(zones.values())
                or not all(names)
            ):
                raise MeshError("MESH_REGION_DRIFT")
            for tag, name in zones.items():
                model.addPhysicalGroup(dimension, [tag], name=name)
            for name, tags in names.items():
                model.addPhysicalGroup(dimension - 1, sorted(tags), name=name)
            model.mesh.setSize(model.getEntities(0), size_m)
            if controls:
                _background(gmsh, controls, size_m)
            if fields:
                from .planar_gaps import field_size

                gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
                model.mesh.setSizeCallback(lambda dim, tag, x, y, z, lc: field_size(x, y, size_m, fields))
            model.mesh.generate(dimension)
            if limit is not None and len(model.mesh.getElementsByType(2)[0]) > limit:
                raise MeshError("MESH_GAP_CELL_BUDGET")
            mesh = _audit(model, dimension, zones, names, expected, loops)
            if controls:
                _check_coverage(mesh, controls)
            return mesh
        finally:
            gmsh.finalize()


def _generate_gaps(loops, minimum, maximum, count, request_text):
    from .gap_precision import numbers
    from .gap_quality import diagnose
    from .intent_compiler import mesh_digest
    from .planar_gaps import MAX_CELLS, MAX_EDGES, budget, estimate_cells, plan_gaps, repair_fields

    if (len(loops) > MAX_EDGES or count > MAX_CELLS
            or sum(max(0, len(r.points)-1) for r in loops) > MAX_EDGES):
        raise MeshError("MESH_GAP_BUDGET")
    source = numbers(loops, minimum, maximum, request_text)
    areas, parents = _rings(loops)
    owners = [r.zone for r, p in zip(loops, parents) if len(p)%2 == 0]
    if len(set(owners)) != len(owners):
        raise MeshError("MESH_REGION_DRIFT")
    report = dict(geometry_digest=mesh_digest(loops), units="m", cells_per_gap=count,
                  number_source=source.provenance,
                  min_size_m=minimum, max_size_m=maximum, attempts=[], retries=0,
                  mesh_qualified=False, physical_verdict=Verdict.UNKNOWN, mechanical_status="UNKNOWN")
    try:
        h, fields, estimate = plan_gaps(loops, areas, parents, minimum, maximum, count, report, source)
        executable_minimum = report["executable_bounds"]["minimum"]
        remaining = 350_000
        for retry in range(2):
            limit = min(MAX_CELLS, remaining)
            boundary = budget(loops, fields, h, estimate, limit)
            report["retries"] = retry
            mesh = _generate(2, loops, (), None, None, executable_minimum, h, (), fields, limit)
            actual = sum(map(len, mesh.cells.values()))
            remaining -= actual
            digest = mesh_digest(dict(vars(mesh), nodes={str(k): v for k, v in mesh.nodes.items()}))
            attempt = dict(background=h, fields=fields, estimate=estimate, boundary_bound=boundary,
                           cells=actual, relative_error=(estimate-actual)/actual, digest=digest)
            report["attempts"].append(attempt)
            results = diagnose(mesh, report["channels"], count)
            attempt.update(channels=results, passed=all(r["passed"] for r in results))
            if attempt["passed"]:
                report.update(mechanical_status=Verdict.PASS, selection="repaired" if retry else "direct")
                report["execution_digest"] = mesh_digest(report)
                return _GapMesh(**vars(mesh), gap_diagnostics=report)
            if retry:
                raise MeshError("MESH_GAP_UNRESOLVED")
            report["adjustments"] = repair_fields(report, h)
            fields = fields + report["adjustments"]
            _, estimate = estimate_cells(loops, fields, h, 96)
    except MeshError as exc:
        report["stop_reason"] = exc.code
        report["execution_digest"] = mesh_digest(report)
        exc.gap_diagnostics = report
        raise
