"""Native topology checks run in an isolated FreeCAD interpreter."""

import json
import math
import os


def _material(shape, reject):
    """Only merge touching solids. Gaps and overlaps are not repair permissions."""
    solids = shape.Solids
    if len(solids) == 1:
        return solids[0]
    if any(a.common(b).Volume > 0 for i, a in enumerate(solids) for b in solids[i + 1 :]):
        reject("overlapping_assembly_parts")
    joined = solids[0].fuse(solids[1:]).removeSplitter()
    if (
        len(joined.Solids) != 1
        or not joined.isValid()
        or not joined.Solids[0].isClosed()
        or not math.isclose(joined.Volume, math.fsum(s.Volume for s in solids), rel_tol=1e-9)
    ):
        reject("unverified_assembly_contact")
    return joined.Solids[0]


def _passage(shape, original, reject):
    """Partition the complement by actual planar rim loops, keeping one bounded fluid solid."""
    import FreeCAD as App
    import Part

    body = _material(shape, reject)
    if len(body.Shells) != 1:
        reject("enclosed_void_in_passage_material")
    caps = []
    for face in body.Faces:
        if not isinstance(face.Surface, Part.Plane):
            continue
        for wire in face.Wires:
            if wire.isSame(face.OuterWire):
                continue
            lid = Part.Face(wire)
            if not wire.isClosed() or not lid.isValid() or not lid.Area > 0:
                reject("invalid_rim_loop")
            caps.append((lid, face.normalAt(0, 0)))
    original["rim_count"] = len(caps)
    if len(caps) < 2:
        reject("missing_passage_openings")
    bounds = body.BoundBox
    pad = bounds.DiagonalLength / 4
    corner = App.Vector(bounds.XMin - pad, bounds.YMin - pad, bounds.ZMin - pad)
    box = Part.makeBox(bounds.XLength + 2 * pad, bounds.YLength + 2 * pad, bounds.ZLength + 2 * pad, corner)
    free = box.cut(body)
    if not free.isValid() or len(free.Solids) != 1:
        reject("ambiguous_material_complement")
    probe = corner + App.Vector(pad / 2, pad / 2, pad / 2)

    def partition(rims):
        split, _ = free.generalFuse([cap for cap, _ in rims])
        pieces = split.Solids
        exterior = [s for s in pieces if s.isInside(probe, 1e-7, False)]
        if len(exterior) != 1 or not all(s.isValid() and s.isClosed() and s.Volume > 0 for s in pieces):
            reject("invalid_passage_partition")
        return pieces, exterior[0], [s for s in pieces if not s.isSame(exterior[0])]

    pieces, exterior, interior = partition(caps)
    # A branch through a wall or a sudden expansion can have a second rim inside the fluid.
    # Only faces separating the interior from the exterior are physical openings.
    exposed = []
    for lid, normal in caps:
        outside = lid.common(exterior).Area
        adjoining = [lid.common(s).Area for s in interior]
        full = sum(math.isclose(a, lid.Area, rel_tol=1e-8) for a in adjoining)
        if math.isclose(outside, lid.Area, rel_tol=1e-8) and full == 1:
            exposed.append((lid, normal))
        elif not (outside == 0 and full == 2):
            reject("partial_or_unverified_rim")
    original["internal_interface_count"] = len(caps) - len(exposed)
    if len(exposed) < 2:
        reject("missing_passage_openings")
    if len(caps) != len(exposed):
        caps = exposed
        pieces, exterior, interior = partition(caps)
    original["rim_count"] = len(caps)
    original["bounded_regions"] = len(interior)
    if len(pieces) != 2 or len(interior) != 1:
        reject("ambiguous_or_leaking_passage")
    (fluid,) = interior
    if (
        len(fluid.Shells) != 1
        or not math.isclose(free.Volume, box.Volume - body.Volume, rel_tol=1e-9)
        or abs(math.fsum(s.Volume for s in pieces) - free.Volume) > 1e-7 * fluid.Volume
        or fluid.common(body).Volume > 1e-9 * fluid.Volume
    ):
        reject("unverified_passage_partition")
    original["material_volume_m3"] = body.Volume * 1e-9
    original["passage_volume_m3"] = fluid.Volume * 1e-9
    return fluid, body, caps


def _identify_caps(fluid, body, caps, reject):
    """Rebind by geometry after any STEP round trip, never by the old CAD face index."""
    openings = []
    wall_area = 0.0
    for index, face in enumerate(fluid.Faces, 1):
        candidates = [
            (lid, normal)
            for lid, normal in caps
            if math.isclose(lid.Area, face.Area, rel_tol=1e-8)
            and (lid.CenterOfMass - face.CenterOfMass).Length <= 1e-6
            and math.isclose(face.common(lid).Area, face.Area, rel_tol=1e-8)
        ]
        contact = face.common(body).Area
        if not candidates:
            if not math.isclose(contact, face.Area, rel_tol=1e-8):
                reject("unverified_passage_wall")
            wall_area += face.Area
            continue
        if (
            len(candidates) != 1
            or contact > 1e-8 * face.Area
            or face.normalAt(0, 0).dot(candidates[0][1]) < 1 - 1e-8
        ):
            reject("unverified_passage_cap")
        openings.append("1:" + str(index))
        caps.remove(candidates[0])
    if caps or not wall_area > 0:
        reject("unmatched_passage_rims")
    return dict(face_ids=openings, wall_area_m2=wall_area * 1e-6)


def _cavity(shape, voids, source, reject):
    """A point can select a cavity, but cannot excuse an insert or a bad volume partition."""
    import FreeCAD as App
    import Part

    point = os.environ.get("OMP_CAVITY_POINT_M")
    if point is None and (len(shape.Solids) != 1 or len(voids) != 1):
        reject("expected_unique_cavity_in_single_body")
    envelopes = []
    for i, body in enumerate(shape.Solids, 1):
        enclosing = Part.makeSolid(body.OuterShell)
        if not enclosing.isValid() or not enclosing.isClosed() or not enclosing.Volume > 0:
            reject("unverified_outer_shell")
        if any(enclosing.common(s).Volume != 0 or not enclosing.distToShape(s)[0] > 1e-7 for s in envelopes):
            reject("interacting_cavity_hosts")
        envelopes.append(enclosing)
        local = [s for s, entry in zip(voids, source["cavities"]) if entry["body"] == i]
        if not math.isclose(enclosing.Volume - body.Volume, math.fsum(s.Volume for s in local), rel_tol=1e-8):
            reject("unverified_cavity_partition")
        for j, region in enumerate(local):
            if (
                not math.isclose(enclosing.common(region).Volume, region.Volume, rel_tol=1e-8)
                or not 0 <= body.common(region).Volume <= 1e-9 * region.Volume
                or not enclosing.OuterShell.distToShape(region.OuterShell)[0] > 1e-7
                or any(s.common(region).Volume != 0 or not s.distToShape(region)[0] > 1e-7 for s in local[:j])
            ):
                reject("unverified_cavity_partition")
    if point is None:
        return voids[0]
    coords = source["requested_point_m"]
    probe = App.Vector(*(v * 1000 for v in coords))
    for region, entry in zip(voids, source["cavities"]):
        entry["contains_point"] = region.isInside(probe, 1e-7, False)
    hits = [i for i, entry in enumerate(source["cavities"]) if entry["contains_point"]]
    if len(hits) != 1:
        reject("expected_one_cavity_at_point")
    index = hits[0]
    selected = source["cavities"][index]
    source["selection"] = dict(point_m=coords, body=selected["body"], shell=selected["shell"])
    _confirm_point(voids[index], source["selection"], reject)
    return voids[index]


def _confirm_point(solid, selection, reject):
    import FreeCAD as App
    import Part

    probe = App.Vector(*(v * 1000 for v in selection["point_m"]))
    # Recheck against the actual returned shape, including a reimported draft.
    clearance = solid.OuterShell.distToShape(Part.Vertex(probe))[0]
    native_tolerance = solid.getTolerance(1)
    if not 0 < native_tolerance < math.inf:
        reject("unverified_cavity_tolerance")
    tolerance = max(1e-7, native_tolerance)
    if not solid.isInside(probe, tolerance, False) or not tolerance < clearance < math.inf:
        reject("unverified_cavity_clearance")
    selection.update(clearance_m=clearance * 1e-3, tolerance_m=tolerance * 1e-3)


def _circular_rims(solid, index, face):
    """Record only full circles sharing their exact edge with one cylinder."""
    import Part

    rims = {}
    for wire in face.Wires:
        if not wire.isClosed() or len(wire.Edges) != 1:
            return None
        edge = wire.Edges[0]
        circle = edge.Curve
        if not isinstance(circle, Part.Circle) or not edge.isClosed():
            return None
        adjacent = [(i, f) for i, f in enumerate(solid.Faces, 1)
                    if not f.isSame(face) and any(e.isSame(edge) for e in f.Edges)]
        if len(adjacent) != 1 or not isinstance(adjacent[0][1].Surface, Part.Cylinder):
            return None
        side = "outer" if wire.isSame(face.OuterWire) else "inner"
        rims[side] = dict(center_m=[v * 1e-3 for v in circle.Center],
                          radius_m=circle.Radius * 1e-3, perimeter_m=wire.Length * 1e-3,
                          wall_id=f"{index}:{adjacent[0][0]}")
    return rims


def main():
    import Part

    shape = Part.read(os.environ["OMP_STEP_INPUT"])
    if os.environ["OMP_CAD_DOMAIN"] == "candidates" and (
            len(shape.Solids) > 32 or len(shape.Faces) > 4096):
        print('OMP_FEATURES={"blocked":"source_topology_limit"}', flush=True)
        return
    original = dict(
        solids=len(shape.Solids),
        shells=len(shape.Shells),
        faces=len(shape.Faces),
        valid=shape.isValid(),
        sewn=False,
        cavities=[],
    )

    if os.environ.get("OMP_CAVITY_POINT_M"):
        original["requested_point_m"] = json.loads(os.environ["OMP_CAVITY_POINT_M"])

    def reject(reason):
        print(
            "OMP_FEATURES=" + json.dumps(dict(blocked=reason, source=original), allow_nan=False), flush=True
        )
        raise SystemExit(0)

    if os.environ["OMP_CAD_DOMAIN"] == "candidates":
        import hashlib
        import runpy
        from pathlib import Path

        native = runpy.run_path(str(Path(__file__).with_name("_native_domains.py")))
        try:
            export = None
            if os.environ.get("OMP_SELECTED_STEP"):
                export = runpy.run_path(str(Path(__file__).with_name("_native_export.py")),
                                        init_globals=native)["export_selected"]
            result = native["analyze"](shape, json.loads(os.environ["OMP_DOMAIN_POINT"]), export)
            with open(os.environ["OMP_STEP_INPUT"], "rb") as stream:
                result["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
            result.update(source=original, native_unit="mm")
            print("OMP_FEATURES=" + json.dumps(result, allow_nan=False), flush=True)
        except ValueError as exc:
            reject(str(exc))
        except Exception:
            reject("native_geometry_failure")
        return

    if not original["valid"] or not original["faces"]:
        reject("invalid_or_empty_cad")
    if not shape.Solids and os.environ["OMP_CAD_FORMAT"] == "IGES":
        area = shape.Area
        shape.sewShape()
        if (
            not shape.isValid()
            or len(shape.Shells) != 1
            or not shape.Shells[0].isClosed()
            or len(shape.Shells[0].Faces) != original["faces"]
            or not math.isclose(shape.Shells[0].Area, area, rel_tol=1e-8)
        ):
            reject("iges_requires_closed_surface_set")
        shape = Part.makeSolid(shape.Shells[0])
        original["sewn"] = True
    if not shape.Solids or sum(len(s.Faces) for s in shape.Solids) != len(shape.Faces):
        reject("missing_solid_or_unbound_faces")
    if any(not s.isValid() or not s.isClosed() or not s.Volume > 0 for s in shape.Solids):
        reject("unverified_solid")
    voids = []
    for i, body in enumerate(shape.Solids, 1):
        outer = body.OuterShell
        for j, shell in enumerate(body.Shells, 1):
            if not shell.isSame(outer):
                cavity = Part.makeSolid(shell)
                if not shell.isClosed() or not cavity.isValid() or not cavity.Volume > 0:
                    reject("unverified_inner_shell")
                voids.append(cavity)
                original["cavities"].append(dict(body=i, shell=j, volume_m3=cavity.Volume * 1e-9))
    passage = os.environ["OMP_CAD_DOMAIN"] == "passage"
    if passage:
        shape, material, caps = _passage(shape, original, reject)
    elif os.environ["OMP_CAD_DOMAIN"] == "cavity":
        shape = _cavity(shape, voids, original, reject)
    if os.environ.get("OMP_DRAFT_STEP"):
        if len(shape.Solids) != 1 or len(shape.Solids[0].Shells) != 1:
            reject("ambiguous_draft_domain")
        shape.exportStep(os.environ["OMP_DRAFT_STEP"])
        reread = Part.read(os.environ["OMP_DRAFT_STEP"])
        if (
            not reread.isValid()
            or len(reread.Solids) != 1
            or len(reread.Solids[0].Shells) != 1
            or not reread.Solids[0].isClosed()
            or len(reread.Faces) != len(shape.Faces)
            or not math.isclose(reread.Volume, shape.Volume, rel_tol=1e-8)
            or not math.isclose(reread.Area, shape.Area, rel_tol=1e-8)
            or (reread.Solids[0].CenterOfMass - shape.Solids[0].CenterOfMass).Length > 1e-7
            or not math.isclose(reread.common(shape).Volume, shape.Volume, rel_tol=1e-8)
        ):
            reject("unverified_draft_round_trip")
        shape = reread
    solids = shape.Solids
    if "selection" in original and os.environ.get("OMP_DRAFT_STEP"):
        selection = original["selection"]
        selection["source_clearance_m"] = selection["clearance_m"]
        selection["source_tolerance_m"] = selection["tolerance_m"]
        _confirm_point(solids[0], selection, reject)
    result = dict(
        source=original,
        solid_count=len(solids),
        valid=shape.isValid(),
        faces=[],
        separations=[],
        components=[
            dict(id=i, shells=len(s.Shells), volume_m3=s.Volume * 1e-9) for i, s in enumerate(solids, 1)
        ],
    )
    if passage:
        result["openings"] = _identify_caps(solids[0], material, caps, reject)
    for i, solid in enumerate(solids, 1):
        for j, face in enumerate(solid.Faces, 1):
            planar = isinstance(face.Surface, Part.Plane)
            u, v, w, h = face.ParameterRange
            probe = face.valueAt((u + v) / 2, (w + h) / 2)
            if not face.isInside(probe, 1e-6, True):
                nodes, tris = face.tessellate(max(face.BoundBox.DiagonalLength / 200, 1e-6))
                a, b, c = max(
                    tris, key=lambda t: (nodes[t[1]] - nodes[t[0]]).cross(nodes[t[2]] - nodes[t[0]]).Length
                )
                probe = face.valueAt(*face.Surface.parameter((nodes[a] + nodes[b] + nodes[c]) / 3))
            normal = face.normalAt(*face.Surface.parameter(probe))
            result["faces"].append(
                dict(
                    id=f"{i}:{j}",
                    area_m2=face.Area * 1e-6,
                    centroid_m=[v * 1e-3 for v in face.CenterOfMass],
                    planar=planar,
                    surface=type(face.Surface).__name__,
                    probe_m=[v * 1e-3 for v in probe],
                    bbox_m=[
                        [getattr(face.BoundBox, k + end) * 1e-3 for k in "XYZ"] for end in ("Min", "Max")
                    ],
                    connected_solid=i,
                    outward_normal=list(normal) if planar else None,
                    loops=len(face.Wires),
                )
            )
            if planar:
                if len(face.Wires) == 2:
                    rims = _circular_rims(solid, i, face)
                    if rims:
                        result["faces"][-1]["circular_rims"] = rims
                perimeter = sum(w.Length for w in face.Wires)
                if not perimeter > 0 or not face.Area > 0:
                    reject("invalid_planar_section")
                result["faces"][-1].update(
                    perimeter_m=perimeter * 1e-3, hydraulic_diameter_m=4 * face.Area / perimeter * 1e-3
                )
                for k, other in enumerate(solid.Faces[: j - 1], 1):
                    if (
                        not isinstance(other.Surface, Part.Plane)
                        or normal.dot(other.normalAt(0, 0)) > -0.99999999
                    ):
                        continue
                    delta = (other.CenterOfMass - face.CenterOfMass).dot(normal)
                    if abs(delta) < 1e-7:
                        continue
                    shifted = face.copy()
                    shifted.translate(normal * delta)
                    overlap = shifted.common(other)
                    if overlap.Area > 1e-10:
                        result["separations"].append(
                            dict(
                                faces=[f"{i}:{k}", f"{i}:{j}"],
                                distance_m=abs(delta) * 1e-3,
                                overlap_m2=overlap.Area * 1e-6,
                                kind="fluid_gap_candidate" if delta < 0 else "thin_wall_candidate",
                            )
                        )
    result["min_planar_gap_m"] = min(
        (p["distance_m"] for p in result["separations"] if p["kind"] == "fluid_gap_candidate"), default=None
    )
    result["volume_m3"] = sum(s.Volume for s in solids) * 1e-9
    result["closed"] = all(s.isClosed() for s in solids)
    result["extent_m"] = [
        v * 1e-3 for v in (shape.BoundBox.XLength, shape.BoundBox.YLength, shape.BoundBox.ZLength)
    ]
    print("OMP_FEATURES=" + json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
