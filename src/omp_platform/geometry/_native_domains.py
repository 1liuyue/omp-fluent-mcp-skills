"""FreeCADCmd only. Keep native solids alive for in-process geometry verification."""

import math

import FreeCAD as App
import Part


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def checked(solid):
    require(solid.isValid() and solid.isClosed() and len(solid.Solids) == 1
            and 0 < solid.Volume < math.inf and solid.Shells
            and all(shell.isClosed() for shell in solid.Shells), "invalid_domain_solid")
    return solid


def relative(a, b):
    return abs(a - b) / b


def balance(before, after, scale, limit):
    # OCCT integrates trimmed surfaces relative to the mean of vertex occurrences.
    # Include the opposite side's wires (zero volume) so both integrals use the
    # same reference, even when a cap changes the number of vertex occurrences.
    def volume(solids, other):
        wires = [w for s in other for f in s.Faces for w in f.Wires]
        return Part.makeCompound(solids + wires).Volume

    a, b = volume(before, after), volume(after, before)
    error = abs(a - b) / scale
    require(0 < min(a, b) and error <= limit, "volume_conservation_failed")
    return dict(before_m3=a * 1e-9, after_m3=b * 1e-9, scale_m3=scale * 1e-9, relative_error=error)


def materials(shape):
    parts = shape.Solids
    require(parts and shape.Faces, "missing_solid_or_unbound_faces")
    require(len(parts) <= 32 and len(shape.Faces) <= 4096, "source_topology_limit")
    require(shape.isValid() and sum(len(p.Faces) for p in parts) == len(shape.Faces)
            and sum(len(p.Edges) for p in parts) == len(shape.Edges), "unbound_source_topology")
    groups = [{i} for i in range(len(parts))]
    for i, a in enumerate(parts):
        checked(a)
        for j, b in enumerate(parts[:i]):
            if not a.BoundBox.intersect(b.BoundBox):
                continue
            require(a.common(b).Volume == 0, "overlapping_assembly_parts")
            if a.distToShape(b)[0] > 1e-7:
                continue
            require(Part.makeCompound(a.Faces).common(Part.makeCompound(b.Faces)).Area > 0,
                    "unverified_assembly_contact")
            joined = groups[i] | groups[j]
            for index in joined:
                groups[index] = joined
    result = []
    for i, group in enumerate(groups):
        if i != min(group):
            continue
        others = [parts[j] for j in sorted(group) if j != i]
        body = parts[i]
        if others:
            fused = body.fuse(others).removeSplitter()
            require(fused.isValid() and len(fused.Solids) == 1, "invalid_contact_union")
            body = checked(fused.Solids[0])
            balance([parts[j] for j in group], [body], body.Volume, 1e-8)
        result.append((body, [j + 1 for j in sorted(group)]))
    return result


def rims(bodies):
    result = []
    for i, body in enumerate(bodies, 1):
        for face in body.Faces:
            if not isinstance(face.Surface, Part.Plane):
                continue
            for wire in face.Wires:
                if wire.isSame(face.OuterWire):
                    continue
                require(len(result) < 128, "rim_limit")
                lid = Part.Face(wire)
                require(wire.isClosed() and lid.isValid() and lid.Area > 0
                        and isinstance(lid.Surface, Part.Plane), "invalid_rim_loop")
                require(all(lid.common(b).Area == 0 for b in bodies), "rim_intersects_material")
                require(all(lid.common(other).Area == 0 for other, _, _ in result), "duplicate_rim")
                result.append((lid, face.normalAt(0, 0), i))
    return result


def clearance(solid, point):
    tol = solid.getTolerance(1)
    require(0 < tol < math.inf, "unverified_tolerance")
    tol = max(1e-7, tol)
    gap = min(shell.distToShape(Part.Vertex(point))[0] for shell in solid.Shells)
    return dict(point_m=si(point), tolerance_m=tol * 1e-3, clearance_m=gap * 1e-3,
                inside=gap > tol and solid.isInside(point, tol, False))


def si(point):
    return [x * 1e-3 for x in point]


def witness(solid):
    def probes():
        yield solid.CenterOfMass
        bounds = solid.BoundBox
        yield bounds.Center
        # A face centre can lie in a hole. Sample the trimmed parameter
        # domain and walk inward from an actual surface point.
        for face in sorted(solid.Faces, key=lambda f: -f.Area):
            a, b, c, d = face.ParameterRange
            for u, v in ((.5, .5), (.25, .25), (.75, .75), (.125, .5), (.5, .875)):
                x, y = a + u * (b - a), c + v * (d - c)
                p = face.valueAt(x, y)
                if face.isInside(p, 1e-7, True):
                    normal = face.normalAt(x, y)
                    for k in range(1, 15):
                        yield p - normal * (bounds.DiagonalLength * 10 ** -k)

    for p in probes():
        evidence = clearance(solid, p)
        if evidence["inside"]:
            return evidence
    raise ValueError("no_verified_interior_point")


def partition(free, box, probe, lids):
    split = free.generalFuse([lid for lid, _, _ in lids])[0] if lids else free
    pieces = split.Solids
    require(1 <= len(pieces) <= 65 and split.isValid(), "invalid_partition_or_region_limit")
    exterior, internal = [], []
    for s in pieces:
        checked(s)
        outside = s.isInside(probe, 1e-7, False)
        area = s.common(box.OuterShell).Area
        if outside:
            require(relative(area, box.Area) <= 1e-8 and clearance(s, probe)["inside"],
                    "unverified_outer_boundary")
            exterior.append(s)
        else:
            require(area == 0, "unexpected_outer_contact")
            internal.append(s)
    require(len(exterior) == 1, "ambiguous_exterior")
    return exterior[0], internal


def classify(lids, exterior, regions):
    exposed, sections = [], []
    for rim in lids:
        lid = rim[0]
        areas = [lid.common(s).Area for s in [exterior] + regions]
        require(all(a == 0 or relative(a, lid.Area) <= 1e-8 for a in areas)
                and sum(a > 0 for a in areas) == 2, "partial_or_unverified_rim")
        if areas[0]:
            exposed.append((rim, next(i for i, a in enumerate(areas[1:]) if a)))
        else:
            sections.append(rim)
    return exposed, sections


def extract_domains(shape):
    """Return (partition evidence, source solids, final bounded solids, material groups, ports)."""
    groups = materials(shape)
    bodies = [b for b, _ in groups]
    lids = rims(bodies)
    bounds = shape.BoundBox
    pad = bounds.DiagonalLength / 4
    corner = App.Vector(bounds.XMin - pad, bounds.YMin - pad, bounds.ZMin - pad)
    box = Part.makeBox(bounds.XLength + 2*pad, bounds.YLength + 2*pad, bounds.ZLength + 2*pad, corner)
    probe = corner + App.Vector(pad/2, pad/2, pad/2)
    free = box.cut(bodies)
    outer, cavities = partition(free, box, probe, [])
    conservation = balance([box], bodies + free.Solids, box.Volume, 1e-8)
    outside, first = partition(free, box, probe, lids)
    initial_exterior = outside
    exposed, sections = classify(lids, outside, first)
    if sections:
        confirmed = [rim for rim, _ in exposed]
        outside, regions = partition(free, box, probe, confirmed)
        exposed, remaining = classify(confirmed, outside, regions)
        require(not remaining, "unverified_final_openings")
    else:
        regions = first
    ports = [i for _, i in exposed]
    scale = math.fsum(s.Volume for i, s in enumerate(regions) if i in ports)
    checks = []
    if lids:
        scale = scale or math.fsum(s.Volume for s in regions)
        require(scale > 0, "no_verified_internal_region")
        checks.append(balance(free.Solids, [outside] + regions, scale, 1e-7))
        if sections:
            checks.append(balance(free.Solids, first + [initial_exterior], scale, 1e-7))
    owners = []
    overlaps = []
    for i, s in enumerate(regions):
        matches = [j for j, c in enumerate(cavities, 1) if s.common(c).Volume > 0]
        if i in ports:
            require(not matches and relative(s.common(outer).Volume, s.Volume) <= 1e-7,
                    "passage_outside_open_complement")
            owners.append(0)
        else:
            require(len(matches) == 1, "unexplained_sealed_region")
            c = cavities[matches[0] - 1]
            require(relative(s.common(c).Volume, s.Volume) <= 1e-7
                    and relative(c.Volume, s.Volume) <= 1e-7, "changed_cavity")
            owners.append(matches[0])
        overlap = max([abs(s.common(b).Volume) / s.Volume for b in bodies] +
                      [abs(s.common(t).Volume) / min(s.Volume, t.Volume) for t in regions[:i]])
        require(overlap <= 1e-9, "overlapping_domain")
        overlaps.append(overlap)
    require(sorted(i for i in owners if i) == list(range(1, len(cavities)+1)), "missing_cavity")
    report = dict(conservation=conservation, partitions=checks, rim_count=len(lids),
                  internal_sections=len(sections), opening_regions=[i+1 for i in ports],
                  exterior_probe=clearance(outer, probe), exterior_volume_m3=outside.Volume * 1e-9,
                  unsealed_volumes_m3=[s.Volume * 1e-9 for s in [outer] + cavities],
                  unsealed_owners=owners, overlap_ratios=overlaps,
                  materials=[dict(sources=ids, volume_m3=b.Volume * 1e-9, centroid_m=si(b.CenterOfMass),
                                  area_m2=b.Area * 1e-6,
                                  external_m2=outside.common(Part.makeCompound(b.Faces)).Area * 1e-6,
                                  outer_area_m2=b.OuterShell.Area * 1e-6) for b, ids in groups])
    return report, shape.Solids, regions, bodies, exposed


def describe(solid, index, point):
    bounds = solid.optimalBoundingBox()
    result = dict(region=index, valid=solid.isValid(), closed=solid.isClosed(),
                  shells=len(solid.Shells), volume_m3=solid.Volume * 1e-9,
                  centroid_m=si(solid.CenterOfMass), area_m2=solid.Area * 1e-6,
                  bbox_m=[[getattr(bounds, k + end) * 1e-3 for k in "XYZ"] for end in ("Min", "Max")],
                  witness=witness(solid), face_count=len(solid.Faces), faces=[])
    if point is not None:
        result["selection"] = clearance(solid, App.Vector(*(v * 1000 for v in point)))
    for j, f in enumerate(solid.Faces, 1):
        plane = isinstance(f.Surface, Part.Plane)
        result["faces"].append(dict(id=f"{index}:{j}", area_m2=f.Area * 1e-6,
                                    centroid_m=si(f.CenterOfMass), loops=len(f.Wires), planar=plane,
                                    outward_normal=list(f.normalAt(0, 0)) if plane else None,
                                    surface=type(f.Surface).__name__, kind="source_surface"))
    return result


def analyze(shape, point):
    report, parts, regions, bodies, exposed = extract_domains(shape)
    sources = [describe(s, i, point) for i, s in enumerate(parts, 1)]
    bounded = []
    for i, s in enumerate(regions):
        item = describe(s, i+1, point)
        bounded.append(item)
        caps = {k: rim for k, (rim, owner) in enumerate(exposed, 1) if i == owner}
        for face, entry in zip(s.Faces, item["faces"]):
            contacts = [(n, face.common(b).Area) for n, b in enumerate(bodies, 1)
                        if face.BoundBox.intersect(b.BoundBox)]
            contacts = [(n, a) for n, a in contacts if a]
            matches = [(k, face.common(lid).Area) for k, (lid, _, _) in caps.items()
                       if face.BoundBox.intersect(lid.BoundBox)]
            matches = [(k, a) for k, a in matches if a]
            require(len(contacts) + len(matches) == 1, "ambiguous_boundary_source")
            inner = not any(face.isSame(f) for f in s.OuterShell.Faces)
            if contacts:
                material, area = contacts[0]
                entry.update(kind="obstacle_wall" if inner else "wall", material=material)
            else:
                k, area = matches[0]
                lid, normal, material = caps.pop(k)
                require(not inner and entry["planar"] and entry["loops"] == 1
                        and relative(area, lid.Area) <= 1e-8
                        and (face.CenterOfMass - lid.CenterOfMass).Length <= 1e-6
                        and face.normalAt(0, 0).dot(normal) >= 1 - 1e-8, "unverified_opening")
                entry.update(kind="opening", rim=k, material=material,
                             rim_area_m2=lid.Area * 1e-6, rim_normal=list(normal))
            require(relative(area, face.Area) <= 1e-8, "incomplete_boundary_coverage")
            entry["covered_m2"] = area * 1e-6
        require(not caps, "missing_opening")
    report.update(sources=sources, regions=bounded)
    return report
