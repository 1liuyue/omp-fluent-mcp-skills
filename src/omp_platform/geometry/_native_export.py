"""FreeCADCmd callback with _native_domains globals supplied by runpy."""
import os


def edge_record(edge):
    return dict(length_m=edge.Length * 1e-3, centroid_m=si(edge.CenterOfMass),
                curved=not isinstance(edge.Curve, Part.Line),
                samples_m=[si(edge.valueAt(edge.FirstParameter + t * (edge.LastParameter-edge.FirstParameter)))
                           for t in (0, .25, .5, .75, 1)])


def export_selected(solid, original, point):
    path = os.environ["OMP_SELECTED_STEP"]
    require(not os.path.exists(path), "existing_draft")
    solid.exportStep(path)
    read = Part.read(path)
    after, = read.Solids
    checked(after)
    require(len(read.Faces) == len(after.Faces) and read.isValid(), "extra_draft_geometry")
    row = describe(after, 1, point)
    require(row["selection"]["inside"] and row["shells"] == original["shells"], "changed_shells")
    tol = max(1e-9, math.dist(*original["bbox_m"]) * 1e-7)
    require(relative(after.Volume, solid.Volume) <= 1e-6
            and all(math.dist(a, b) <= tol for a, b in zip(row["bbox_m"], original["bbox_m"]))
            and math.dist(row["centroid_m"], original["centroid_m"]) <= tol, "draft_scale")
    for a, b in ((solid, after), (after, solid)):
        require(abs(a.cut(b).Volume) <= solid.Volume * 1e-6, "changed_fluid_space")
    covered = [0.] * len(solid.Faces)
    shells = {}
    for f, record in zip(after.Faces, row["faces"]):
        bounds = f.BoundBox
        bounds.enlarge(tol * 1000)
        matches = [(i, f.common(g).Area) for i, g in enumerate(solid.Faces)
                   if bounds.intersect(g.BoundBox)]
        hits = [(i, area) for i, area in matches if area > 0]
        require(len(hits) == 1, "ambiguous_draft_surface")
        i, area = hits[0]
        require(relative(area, f.Area) <= 1e-6, "incomplete_draft_surface")
        before = original["faces"][i]
        require(shells.setdefault(record["shell"], before["shell"]) == before["shell"]
                and bool(record["shell"]) == bool(before["shell"]), "changed_shell_owner")
        require(record["surface"] == before["surface"] and record["surface"] in ("Plane", "Cylinder", "Sphere"),
                "unsupported_surface")
        if record["planar"]:
            require(sum(a*b for a, b in zip(record["outward_normal"], before["outward_normal"])) >= 1-1e-8,
                    "changed_normal")
        else:
            record.update(radius_m=f.Surface.Radius * .001, center_m=si(f.Surface.Center),
                          axis=list(f.Surface.Axis))
        record.update(source_face=before["id"], material=before["material"], kind=before["kind"],
                      edges=[edge_record(e) for e in f.Edges if e.Length > 1e-10])
        covered[i] += area
    require(len(set(shells.values())) == row["shells"] and
            all(relative(a, b.Area) <= 1e-6 for a, b in zip(covered, solid.Faces)), "incomplete_draft")
    row["obstacle_points_m"] = [witness(Part.makeSolid(s.copy()))["point_m"]
                                for s in solid.Shells if not s.isSame(solid.OuterShell)]
    return row
