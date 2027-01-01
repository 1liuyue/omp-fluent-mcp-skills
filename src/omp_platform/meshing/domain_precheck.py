"""Offline only. No Run, state database, native qualification or input promotion."""
from pathlib import Path
import sys
import tempfile
import time

from ..geometry.domain_draft import signed_geometry
from ..geometry.domain_io import Project, decode, digest, require, write
from ..store import sha256_file
from ..verdicts import Verdict
from .domain_route import estimate, route

_FILES = ("geometry-binding.json", "request.json", "route.json", "quality.json", "readback.json", "volume.msh")


def worker(p, python, binding, mesh, plan, attempt, generate):
    source = p.path(binding["promoted"]["rel_path"])
    request = dict(binding=binding, source=str(source), mesh=str(mesh), generate=generate,
                   min_size_m=plan["min_size_m"], **attempt)
    with tempfile.TemporaryDirectory(prefix="omp-tet-") as tmp:
        write(Path(tmp)/"job.json", request)
        argv = [python, "-P", "-m", "omp_platform.meshing.domain_worker", tmp]
        out, err = p.run(argv, dict(PYTHONPATH=Path(__file__).resolve().parents[2]), plan["timeout_s"])
    marker = b"OMP_OFFLINE="
    require(out.count(marker) == 1 and marker not in err, "unavailable_gmsh_worker")
    return decode(out.split(marker)[1].splitlines()[0])


def passed(directory, sha, readback, attempts):
    return dict(status="precheck_passed", mechanical_status=Verdict.PASS.value, geometry_promoted=True,
                mesh_qualified=False, solver_ready=False, physical_verdict=Verdict.UNKNOWN.value,
                requires_native_mesh_check=True, directory=directory, attempts=attempts,
                external_mesh_import=dict(path=directory+"/volume.msh", sha256=sha, coord_unit="m",
                                          dimension=3, topology="tet", producer_tool="gmsh-occ-tet",
                                          cell_count=readback["cell_count"],
                                          zones=readback["zones"]))


def verify_existing(p, directory, python):
    require(not directory.is_absolute(), "expected_relative_precheck")
    folder = p.path(directory)
    require(folder.parent == p.root/"work/mesh-precheck" and not folder.name.startswith("."),
            "invalid_precheck_directory")
    manifest = p.read(folder/"manifest.json")
    hashes = {n: p.observe(folder/n) for n in _FILES}
    require(manifest["sha256"] == hashes and manifest["directory"] == p.relative(folder), "changed_precheck")
    req = p.read(folder/"request.json")
    binding = signed_geometry(p, req["geometry"])
    require(hashes["geometry-binding.json"] == digest(binding), "changed_geometry_binding")
    plan = route(binding, req["recipe"], p.limits)
    recorded = p.read(folder/"route.json")
    attempts = recorded.pop("attempts")
    require(recorded == plan and 1 <= len(attempts) <= 2, "changed_route")
    used = 0
    size = plan["size_m"]
    for i, item in enumerate(attempts):
        params = estimate(plan, size, used)
        require(all(item[k] == v for k, v in params.items())
                and type(item["generated"]) is int and 0 < item["generated"] <= params["remaining"]
                and bool(item["quality"]["failures"]) == (i < len(attempts)-1), "invalid_attempt")
        used += item["generated"]
        size *= .7
    with p.slot():
        result = worker(p, python, binding, folder/"volume.msh", plan, params, False)
    require("blocked" not in result, result.get("blocked"))
    require(not result["quality"]["failures"], "mesh_quality_failed")
    require(result["sha256"] == hashes["volume.msh"] == item["sha256"]
            and digest(result["quality"]) == hashes["quality.json"] == digest(item["quality"])
            and digest(result["readback"]) == hashes["readback.json"]
            and result["readback"]["cell_count"] == item["generated"]
            and digest(result["occ"]) == digest(item["occ"]), "mesh_replay_mismatch")
    p.unchanged()
    return passed(p.relative(folder), result["sha256"], result["readback"], attempts)


def build(p, geometry, recipe, python, attempts):
    binding = signed_geometry(p, geometry)
    plan = route(binding, recipe, p.limits)
    size = plan["size_m"]
    used = 0
    with p.slot(), p.stage("mesh-precheck") as (stage, target):
        for i in range(2):
            attempt = estimate(plan, size, used)
            mesh = stage/"volume.msh"
            started = time.monotonic()
            attempts.append(attempt)
            try:
                result = worker(p, python, binding, mesh, plan, attempt, True)
            finally:
                attempt["seconds"] = time.monotonic()-started
            attempt.update({k: v for k, v in result.items() if k != "readback"})
            require("blocked" not in result, result.get("blocked"))
            require(sha256_file(mesh) == result["sha256"], "changed_worker_mesh")
            used += result["generated"]
            failures = result["quality"]["failures"]
            if not failures:
                break
            # Quarantine the rejected bytes separately from every publishable mesh.
            rejected = p.path(stage.parent / (".rejected-" + stage.name.removeprefix(".pending-") + str(i)))
            rejected.mkdir()
            mesh.rename(rejected/"volume.rejected")
            attempt["diagnostic"] = p.relative(rejected)
            write(rejected/"failure.json", attempt)
            require(i == 0, "repair_exhausted")
            size *= .7
        write(stage/"request.json", dict(geometry=Path(geometry).as_posix(), recipe=recipe))
        write(stage/"geometry-binding.json", binding)
        write(stage/"route.json", dict(plan, attempts=attempts))
        write(stage/"quality.json", result["quality"])
        write(stage/"readback.json", result["readback"])
        hashes = {n: sha256_file(stage/n) for n in _FILES}
        require(hashes["volume.msh"] == result["sha256"], "changed_final_mesh")
        write(stage/"manifest.json", dict(directory=p.relative(target), sha256=hashes))
    return passed(p.relative(target), result["sha256"], result["readback"], attempts)


def precheck(project, geometry, recipe, verify, python=None):
    p = Project(project)
    python = python or sys.executable
    require(Path(python).is_file(), "gmsh_python_unavailable")
    if verify is not None:
        require(recipe is None and geometry is None, "conflicting_verify_options")
        return verify_existing(p, Path(verify), python)
    require(recipe is not None, "missing_recipe")
    attempts = []
    try:
        return build(p, geometry, p.read(recipe), python, attempts)
    except (ValueError, OSError, RuntimeError) as exc:
        return dict(status="blocked", reason=str(exc), attempts=attempts, solver_ready=False, mesh_qualified=False)
