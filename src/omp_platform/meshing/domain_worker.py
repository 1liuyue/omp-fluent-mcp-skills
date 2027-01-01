"""One isolated OCC import and at most one real meshing invocation."""
import math
from pathlib import Path
import sys

from ..geometry.domain_io import decode, encode, require
from ..store import sha256_file
from .domain_ascii import conditions, read_mesh
from .domain_occ import load_occ, surface_checker
from .gmsh_volume import volume_block, write_fluent


def generate(gmsh, path, selection, physical, faces, request, result):
    model = gmsh.model
    size = request["size_m"]
    for name, value in {"MeshSizeMax": size, "MeshSizeMin": request["min_size_m"], "ElementOrder": 1,
                        "MeshSizeFromPoints": 0, "MeshSizeExtendFromBoundary": 0, "Algorithm3D": 1,
                        "Optimize": 1, "OptimizeThreshold": .4}.items():
        gmsh.option.setNumber("Mesh."+name, value)
    for tag, face in faces.items():
        if face["kind"] != "opening":
            continue
        for _, edge in model.getBoundary([(2, tag)], oriented=False):
            if model.getType(1, edge) == "Circle":
                length = model.occ.getMass(1, edge)
                segments = max(32, math.ceil(length/size))
                require(length/segments >= request["min_size_m"], "rim_size_lower_bound")
                require(segments <= request["remaining"], "rim_cell_budget")
                model.mesh.setTransfiniteCurve(edge, segments+1)
    model.mesh.generate(3)
    elements = model.mesh.getElements(3)
    count = sum(map(len, elements[1]))
    result["generated"] = count
    require(0 < count <= request["remaining"] and list(elements[0]) == [4], "generated_cell_budget_or_type")
    tags, xyz, _ = model.mesh.getNodes()
    points = dict(zip(map(int, tags), xyz.reshape(-1, 3), strict=True))
    coords, types, groups = volume_block(model, points, physical, elements, "interior")
    write_fluent(path, [(selection["fluid"], "fluid", coords, types)], groups, conditions(selection))


def run(folder, result):
    import gmsh

    request = decode((folder/"job.json").read_bytes())
    binding = request["binding"]
    source, mesh = Path(request["source"]), Path(request["mesh"])
    require(sha256_file(source) == binding["promoted"]["sha256"], "changed_occ_input")
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", 1)
        gmsh.option.setString("Geometry.OCCTargetUnit", "M")
        physical, faces, proof = load_occ(gmsh.model, source, binding)
        result.update(occ=proof, gmsh=gmsh.__version__)
        if request["generate"]:
            generate(gmsh, mesh, binding["selection"], physical, faces, request, result)
        before = sha256_file(mesh)
        check = surface_checker(gmsh.model, physical, faces, proof["tolerance_m"])
        readback, quality = read_mesh(mesh, binding, request["remaining"], check)
        require(sha256_file(mesh) == before and readback["cell_count"] == result.get("generated", readback["cell_count"]),
                "changed_mesh")
        result.update(readback=readback, quality=quality, sha256=before)
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    result = {}
    try:
        run(Path(sys.argv[1]), result)
    except Exception as exc:
        result["blocked"] = f"{type(exc).__name__}:{exc}"
    print("OMP_OFFLINE="+encode(result).decode().replace("\n", ""), flush=True)
