"""Bind a signed precheck to an explicit mesh-only CaseGraph without editing project.json."""
from pathlib import Path
import tempfile

from ..geometry.domain_io import Project, digest, require, write
from ..ir import compile_case_graph
from ..project import init_project_run, register_input_file
from ..store import RunStore
from ..verdicts import Verdict
from .domain_precheck import precheck

PROFILE = "internal-steady-rans"
MESH = "inputs/geometry/volume.msh"
RECORD = "inputs/reference/domain-handoff.json"


def check_spec(spec, mesh):
    source = spec["source"]
    recipe = spec["mesh_intent"]["recipe"]
    require(spec["schema_version"] == 4 and source["kind"] == "mesh" and source["rel_path"] == MESH
            and source["dimension"] == 3 and source["coord_unit"] == "m"
            and source["sha256"] == mesh["sha256"] and source["cell_count"] == mesh["cell_count"]
            and recipe["method"] == "external-mesh-import" and recipe["profile"] == PROFILE
            and recipe.get("scale_to_m") is None and recipe["producer_tool"] == "gmsh-occ-tet"
            and recipe["topology"] == "tet" and recipe["max_cells"] >= source["cell_count"]
            and not spec.get("execution"), "invalid_native_handoff")
    region, = spec["topology"]["regions"].values()
    zones = {b["zone"]: b["kind"] for b in spec["expanded_boundaries"].values()}
    require(region["kind"] == "fluid" and len(zones) == len(spec["expanded_boundaries"])
            and {**zones, region["zone"]: "fluid", "interior": "interior"} ==
            {name: item["type"] for name, item in mesh["zones"].items()}, "signed_zone_mismatch")


def replay(p, directory, python=None):
    folder = Path(directory)
    require(not folder.is_absolute() and p.path(folder).parent == p.root/"work/mesh-precheck"
            and not folder.name.startswith("."), "invalid_precheck_directory")
    manifest = p.read(folder/"manifest.json")
    result = precheck(p.root, None, None, folder, python)
    require(result["status"] == "precheck_passed" and result["mechanical_status"] == Verdict.PASS.value
            and result["geometry_promoted"] is True and result["mesh_qualified"] is False,
            "unverified_precheck")
    for name, expected in manifest["sha256"].items():
        require(p.observe(folder/name) == expected, "changed_precheck")
    p.unchanged()
    return dict(precheck=result, manifest=manifest, manifest_sha256=p.observe(folder/"manifest.json"))


def handoff(project, directory, run_id=None, python=None):
    p = Project(project)
    record = replay(p, directory, python)
    mesh = record["precheck"]["external_mesh_import"]
    spec = compile_case_graph(p.read("project.json"))["spec"]
    check_spec(spec, mesh)
    require(spec["resources"].get("min_free_disk_gb"), "missing_resource_limits")
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp)/"domain-handoff.json"
        write(source, record)
        for path, src, sha in ((MESH, p.path(mesh["path"]), mesh["sha256"]), (RECORD, source, digest(record))):
            if not p.path(path).exists():
                register_input_file(p.root, src, category=Path(path).parts[1])
            require(p.observe(path) == sha, "immutable_input_mismatch")
    frozen = init_project_run(p.root, decision="Native mesh qualification only", run_id=run_id)
    store = RunStore(frozen["run_dir"])
    anchor = store.verify_spec_snapshot_integrity()
    check_spec(anchor["spec"], mesh)
    identity = dict(snapshot_sha256=anchor["snapshot_file_sha256"], record_sha256=digest(record))
    store.set_kv("domain_handoff", identity)
    verify_source(store, anchor)
    return dict(status="ok", run_dir=frozen["run_dir"], **identity, mesh_qualified=False,
                solver_ready=False, physical_verdict=Verdict.UNKNOWN.value)


def verify_source(store, anchor):
    from ..geometry.domain_draft import signed_geometry
    from ..project.manager import verify_live_project

    verify_live_project(store, anchor)
    p = Project(store.run_dir.parent.parent)
    record = p.read(RECORD)
    identity = store.get_kv("domain_handoff")
    require(identity == dict(snapshot_sha256=anchor["snapshot_file_sha256"], record_sha256=digest(record)),
            "unbound_handoff")
    result = record["precheck"]
    mesh = result["external_mesh_import"]
    check_spec(anchor["spec"], mesh)
    for path, sha in ((MESH, mesh["sha256"]), (RECORD, digest(record))):
        entry, = (e for e in p.manifest["entries"] if e["rel_path"] == path)
        require(entry["source_type"] == "direct_import" and entry["sha256"] == sha == p.observe(path),
                "unregistered_mesh_input")
    folder = p.path(result["directory"])
    manifest = record["manifest"]
    require(folder.parent == p.root/"work/mesh-precheck" and p.observe(folder/"manifest.json") ==
            record["manifest_sha256"] == digest(manifest) and manifest["sha256"]["volume.msh"] == mesh["sha256"],
            "changed_precheck")
    for name, sha in manifest["sha256"].items():
        require(p.observe(folder/name) == sha, "changed_precheck")
    for rejected in manifest["rejected_attempts"]:
        diagnostic = p.path(rejected["diagnostic"])
        require(p.observe(diagnostic/"failure.json") == rejected["failure_sha256"]
                and p.observe(diagnostic/"volume.rejected") == rejected["mesh_sha256"], "changed_rejected_mesh")
    binding = signed_geometry(p, p.read(folder/"request.json")["geometry"])
    require(digest(binding) == manifest["sha256"]["geometry-binding.json"], "changed_geometry_binding")
    readback = p.read(folder/"readback.json")
    p.unchanged()
    return p, binding["selection"], readback
