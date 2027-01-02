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


def _boundary_integrals(solid, other_wires):
    """Remeasure signed volume from two disjoint sets of oriented faces.

    Non-integrated faces contribute their wires only, preserving the vertex
    occurrences used for the reference. Repeat at the local and shared origins.
    """
    faces = solid.Faces
    parts = (faces[::2], faces[1::2])
    local, shared = [], []
    for index, subset in enumerate(parts):
        if subset:
            padded = subset + [w for f in parts[1-index] for w in f.Wires]
            local.append(Part.makeCompound(padded).Volume * 1e-9)
            shared.append(Part.makeCompound(padded + other_wires).Volume * 1e-9)
    return [math.fsum(local), math.fsum(shared)]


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
    # Measure each component at the very same reference. In particular, the
    # shift for a curved, trimmed surface is not a residual of the balance.
    solids = before + after
    shifts = []
    volumes = []
    boundary_integrals = []
    for i, s in enumerate(solids):
        others = solids[:i] + solids[i+1:]
        shared = volume([s], others) * 1e-9
        boundary_integrals.append(_boundary_integrals(s, [w for t in others for f in t.Faces for w in f.Wires]))
        local = s.Volume * 1e-9
        shifts.append(shared - local)
        volumes.append(local + shifts[-1])
    n = len(before)
    left, right = math.fsum(volumes[:n]), math.fsum(volumes[n:])
    scale_m3 = scale * 1e-9
    error_si = abs(left - right) / scale_m3
    require(error_si <= limit, "component_conservation_failed")
    return dict(before_m3=left, after_m3=right, scale_m3=scale_m3, relative_error=error_si,
                reference_shifts_m3=shifts, shared_components_m3=volumes,
                boundary_integrals_m3=boundary_integrals)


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


def planar_loops(solids):
    count = 0
    for i, solid in enumerate(solids, 1):
        for j, face in enumerate(solid.Faces, 1):
            if not isinstance(face.Surface, Part.Plane):
                continue
            for k, wire in enumerate(face.Wires, 1):
                if wire.isSame(face.OuterWire):
                    continue
                count += 1
                require(count <= 128, "rim_limit")
                lid = Part.Face(wire)
                require(wire.isClosed() and lid.isValid() and 0 < lid.Area < math.inf
                        and isinstance(lid.Surface, Part.Plane), "invalid_rim_loop")
                yield i, j, k, lid, face.normalAt(0, 0)


def boundary_contact(lid, solid, *, complete):
    boundary = Part.makeCompound(solid.Faces)
    require(lid.common(boundary).Area == 0, "coplanar_material_boundary")
    section = lid.section(boundary)
    rim = lid.OuterWire
    # A section may contain isolated tangency vertices in addition to edges.
    if section.Vertexes:
        require(not section.cut(rim).Vertexes and all(v.distToShape(rim)[0] <= 1e-7
                                                   for v in section.Vertexes), "interior_rim_contact")
    if complete:
        require(relative(section.Length, rim.Length) <= 1e-8 and not rim.cut(section).Edges,
                "unverified_rim_perimeter")
    return section.Length


def material_witness(lid, solid, normal):
    tol = max(1e-7, solid.getTolerance(1), lid.getTolerance(1))

    def probes():
        yield lid.CenterOfMass
        # Walk from an edge into the trimmed domain, including concave profiles.
        for edge in lid.Edges:
            t = (edge.FirstParameter + edge.LastParameter) / 2
            p = edge.valueAt(t)
            direction = normal.cross(edge.tangentAt(t))
            for power in range(1, 13):
                offset = direction * (edge.Length * 10 ** -power)
                yield p + offset
                yield p - offset

    for p in probes():
        if not lid.isInside(p, tol, True):
            continue
        rim_gap = lid.OuterWire.distToShape(Part.Vertex(p))[0]
        centre = clearance(solid, p)
        gap = min(rim_gap, centre["clearance_m"] * 1000)
        if not centre["inside"] or gap <= 4 * tol:
            continue
        step = gap / 2
        sides = [clearance(solid, p + normal * d) for d in (-step, step)]
        if all(a["inside"] for a in sides):
            return dict(centre=centre, sides=sides, offset_m=step * 1e-3, normal=list(normal),
                        rim_clearance_m=rim_gap * 1e-3, tolerance_m=tol * 1e-3)
    raise ValueError("no_continuous_material_witness")


def rims(groups, parts):
    bodies = [b for b, _ in groups]
    original = list(planar_loops(parts))
    # Fusion can erase an entire plugged rim. Check the original interfaces
    # first, allowing only perimeter contact at a matching assembly seam.
    if len(parts) != len(groups):
        for owner, _, _, lid, _ in original:
            for j, part in enumerate(parts, 1):
                if j != owner and lid.BoundBox.intersect(part.BoundBox):
                    require(lid.common(part).Area == 0, "assembly_blocks_rim")
                    boundary_contact(lid, part, complete=False)

    result, excluded = [], []
    loops = original if len(parts) == len(groups) else planar_loops(bodies)
    for i, face, wire, lid, normal in loops:
        for j, other in enumerate(bodies, 1):
            if i != j:
                require(lid.common(other).Area == 0 and lid.distToShape(other)[0] >
                        max(1e-7, other.getTolerance(1), lid.getTolerance(1)), "foreign_rim_contact")
        body, ids = groups[i-1]
        covered = lid.common(body).Area
        perimeter = boundary_contact(lid, body, complete=True)
        if covered:
            require(relative(covered, lid.Area) <= 1e-8 and not lid.cut(body).Faces,
                    "partial_material_section")
            # A support must already be continuous in one pre-union source.
            owners = [n for n in ids if lid.common(parts[n-1]).Area > 0]
            require(len(owners) == 1, "ambiguous_support_source")
            source = parts[owners[0]-1]
            if len(ids) > 1:
                require(not lid.cut(source).Faces and all(
                    lid.distToShape(parts[n-1])[0] > 1e-7 for n in ids if n != owners[0]),
                    "assembly_support_interface")
                boundary_contact(lid, source, complete=True)
            excluded.append(dict(material=i, source=owners[0], face=face, wire=wire,
                                 area_m2=lid.Area * 1e-6, covered_m2=covered * 1e-6,
                                 remaining_m2=0., boundary_overlap_m2=0., interior_contacts=0,
                                 foreign_contacts=0, perimeter_m=lid.OuterWire.Length * 1e-3,
                                 boundary_length_m=perimeter * 1e-3,
                                 witness=material_witness(lid, source, normal)))
        else:
            require(all(lid.common(other).Area == 0 for other, _, _ in result), "duplicate_rim")
            result.append((lid, normal, i))
    return result, dict(source_rims=len(original), planar_rims=len(result) + len(excluded),
                        material_section_count=len(excluded), material_sections=excluded)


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
    lids, diagnostics = rims(groups, shape.Solids)
    bounds = shape.BoundBox
    pad = bounds.DiagonalLength / 4
    corner = App.Vector(bounds.XMin - pad, bounds.YMin - pad, bounds.ZMin - pad)
    lengths = [getattr(bounds, axis+"Length") + 2*pad for axis in "XYZ"]
    box = Part.makeBox(*lengths, corner)
    probe = corner + App.Vector(pad/2, pad/2, pad/2)
    free = box.cut(bodies)
    outer, cavities = partition(free, box, probe, [])
    unsealed = [outer] + cavities
    conservation = balance([box], bodies + unsealed, box.Volume, 1e-8)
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
        checks.append(balance(unsealed, [outside] + regions, scale, 1e-7))
        if sections:
            checks.append(balance(unsealed, [initial_exterior] + first, scale, 1e-7))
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
                  box_lengths_m=si(lengths), box_volume_m3=box.Volume * 1e-9,
                  unsealed_cavities=[dict(centroid_m=si(c.CenterOfMass), bbox_m=bbox(c)) for c in cavities],
                  internal_sections=len(sections), opening_regions=[i+1 for i in ports],
                  exterior_probe=clearance(outer, probe), exterior_volume_m3=outside.Volume * 1e-9,
                  unsealed_volumes_m3=[s.Volume * 1e-9 for s in [outer] + cavities],
                  unsealed_owners=owners, overlap_ratios=overlaps,
                  materials=[dict(sources=ids, face_count=len(b.Faces),
                                  volume_m3=b.Volume * 1e-9, centroid_m=si(b.CenterOfMass),
                                  area_m2=b.Area * 1e-6, bbox_m=bbox(b),
                                  outer_centroid_m=si(b.OuterShell.CenterOfMass),
                                  external_m2=outside.common(Part.makeCompound(b.Faces)).Area * 1e-6,
                                  outer_area_m2=b.OuterShell.Area * 1e-6) for b, ids in groups])
    if sections:
        report["first_partition"] = dict(exterior_m3=initial_exterior.Volume * 1e-9,
                                         regions_m3=[s.Volume * 1e-9 for s in first])
    report.update(diagnostics)
    return report, shape.Solids, regions, bodies, exposed


def bbox(shape):
    bounds = shape.optimalBoundingBox()
    return [[getattr(bounds, k + end) * 1e-3 for k in "XYZ"] for end in ("Min", "Max")]


def describe(solid, index, point):
    result = dict(region=index, valid=solid.isValid(), closed=solid.isClosed(),
                  shells=len(solid.Shells), volume_m3=solid.Volume * 1e-9,
                  centroid_m=si(solid.CenterOfMass), area_m2=solid.Area * 1e-6,
                  bbox_m=bbox(solid),
                  witness=witness(solid), face_count=len(solid.Faces), faces=[])
    if point is not None:
        result["selection"] = clearance(solid, App.Vector(*(v * 1000 for v in point)))
    shells = [solid.OuterShell] + [s for s in solid.Shells if not s.isSame(solid.OuterShell)]
    for j, f in enumerate(solid.Faces, 1):
        plane = isinstance(f.Surface, Part.Plane)
        shell, = [n for n, s in enumerate(shells) if any(f.isSame(a) for a in s.Faces)]
        result["faces"].append(dict(id=f"{index}:{j}", area_m2=f.Area * 1e-6,
                                    bbox_m=bbox(f), shell=shell,
                                    centroid_m=si(f.CenterOfMass), loops=len(f.Wires), planar=plane,
                                    outward_normal=list(f.normalAt(0, 0)) if plane else None,
                                    surface=type(f.Surface).__name__, kind="source_surface"))
    return result


def analyze(shape, point, export=None):
    report, parts, regions, bodies, exposed = extract_domains(shape)
    sources = [describe(s, i, point) for i, s in enumerate(parts, 1)]
    bounded = []
    for i, s in enumerate(regions):
        item = describe(s, i+1, point)
        item["inner_shells"] = []
        for shell in s.Shells:
            if shell.isSame(s.OuterShell):
                continue
            contacts = [(n, shell.common(b.OuterShell).Area) for n, b in enumerate(bodies, 1)]
            matches = [(n, area) for n, area in contacts if area]
            require(len(matches) == 1, "ambiguous_obstacle_shell")
            material, area = matches[0]
            require(relative(area, shell.Area) <= 1e-8
                    and relative(area, bodies[material-1].OuterShell.Area) <= 1e-8,
                    "incomplete_obstacle_shell")
            item["inner_shells"].append(dict(material=material, area_m2=shell.Area * 1e-6,
                                             covered_m2=area * 1e-6, bbox_m=bbox(shell),
                                             centroid_m=si(shell.CenterOfMass)))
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
            inner = entry["shell"]
            if contacts:
                material, area = contacts[0]
                if inner:
                    require(item["inner_shells"][inner-1]["material"] == material,
                            "inconsistent_obstacle_shell")
                entry.update(kind="obstacle_wall" if inner else "wall", material=material)
            else:
                k, area = matches[0]
                lid, normal, material = caps.pop(k)
                require(not inner and entry["planar"] and entry["loops"] == 1
                        and relative(area, lid.Area) <= 1e-8
                        and (face.CenterOfMass - lid.CenterOfMass).Length <= 1e-6
                        and face.normalAt(0, 0).dot(normal) >= 1 - 1e-8, "unverified_opening")
                entry.update(kind="opening", rim=k, material=material,
                             rim_centroid_m=si(lid.CenterOfMass),
                             rim_area_m2=lid.Area * 1e-6, rim_normal=list(normal))
            require(relative(area, face.Area) <= 1e-8, "incomplete_boundary_coverage")
            entry["covered_m2"] = area * 1e-6
        require(not caps, "missing_opening")
    report.update(sources=sources, regions=bounded)
    if export is not None:
        hits = [i for i, row in enumerate(bounded) if row["selection"]["inside"]]
        if len(hits) == 1 and not any(row["selection"]["inside"] for row in sources):
            index = hits[0]
            report["export"] = export(regions[index], bounded[index], point)
    return report
