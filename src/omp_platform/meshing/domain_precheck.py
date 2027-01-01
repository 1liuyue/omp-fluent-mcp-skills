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


def diagnostic(p, target, index):
    return p.path(target.with_name(f".rejected-{target.name}-{index}"))


def check_attempt(item, params, result, mesh_sha, diagnostic_path=None):
    """Both modes use the worker's independent ASCII readback, including OCC coverage."""
    require("blocked" not in result, result.get("blocked"))
    # Outer elapsed time includes job setup and teardown. Project.run enforces
    # the separate worker timeout while the process is under supervision.
    seconds = item["seconds"]
    require(type(seconds) in (float, int) and 0 <= seconds < 600, "invalid_attempt_time")
    count = result["readback"]["cell_count"]
    require(type(count) is int and 0 < count <= params["remaining"], "generated_cell_budget_or_type")
    failures = result["quality"]["failures"]
    expected = dict(params, generated=count, seconds=seconds, sha256=mesh_sha,
                    quality=result["quality"], occ=result["occ"], gmsh=result["gmsh"])
    if diagnostic_path is not None:
        require(failures and all(f in ("curved_volume", "tetra_shape")
                                 or f.startswith(("port_area:", "wall_area:")) for f in failures),
                "invalid_repair_cause")
        expected["diagnostic"] = diagnostic_path
    else:
        require(not failures, "mesh_quality_failed")
    require(result["sha256"] == mesh_sha and digest(item) == digest(expected), "mesh_replay_mismatch")
    return count


def rejected_record(p, target, index, item, result, binding, request):
    folder = diagnostic(p, target, index)
    report = folder/"failure.json"
    require(item["diagnostic"] == p.relative(folder) and digest(p.read(report)) == digest(item),
            "inconsistent_failure_report")
    mesh_sha = p.observe(folder/"volume.rejected")
    require(mesh_sha == result["sha256"], "changed_rejected_mesh")
    return dict(precheck=target.name, index=index, diagnostic=p.relative(folder),
                mesh_sha256=mesh_sha, failure_sha256=p.observe(report),
                readback_sha256=digest(result["readback"]), geometry_binding_sha256=digest(binding),
                request_sha256=digest(request))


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
    require(digest(recorded) == digest(plan) and isinstance(attempts, list)
            and 1 <= len(attempts) <= 2, "changed_route")
    history = manifest.get("rejected_attempts", [])
    require(isinstance(history, list) and len(history) == len(attempts)-1, "invalid_attempt_history")
    used = 0
    size = plan["size_m"]
    with p.slot():
        for i, item in enumerate(attempts):
            params = estimate(plan, size, used)
            rejected = i < len(history)
            diag = diagnostic(p, folder, i)
            if rejected:
                require(item["diagnostic"] == p.relative(diag), "invalid_diagnostic")
                mesh = diag/"volume.rejected"
                p.observe(diag/"failure.json")
            else:
                require(not diag.exists(), "unexpected_rejected_attempt")
                mesh = folder/"volume.msh"
            mesh_sha = p.observe(mesh)
            result = worker(p, python, binding, mesh, plan, params, False)
            used += check_attempt(item, params, result, mesh_sha, p.relative(diag) if rejected else None)
            if rejected:
                record = rejected_record(p, folder, i, item, result, binding, req)
                require(digest(record) == digest(history[i]), "changed_rejected_attempt")
                size *= .7
    require(sum(item["seconds"] for item in attempts) < 600, "invalid_attempt_time")
    require(digest(result["quality"]) == hashes["quality.json"]
            and digest(result["readback"]) == hashes["readback.json"], "mesh_replay_mismatch")
    p.unchanged()
    return passed(p.relative(folder), result["sha256"], result["readback"], attempts)


def build(p, geometry, recipe, python, attempts):
    binding = signed_geometry(p, geometry)
    plan = route(binding, recipe, p.limits)
    request = dict(geometry=Path(geometry).as_posix(), recipe=recipe)
    history = []
    size = plan["size_m"]
    used = 0
    with p.slot(), p.stage("mesh-precheck") as (stage, target):
        for i in range(2):
            params = estimate(plan, size, used)
            attempt = params.copy()
            mesh = stage/"volume.msh"
            started = time.monotonic()
            attempts.append(attempt)
            try:
                result = worker(p, python, binding, mesh, plan, params, True)
            finally:
                attempt["seconds"] = time.monotonic()-started
            attempt.update({k: v for k, v in result.items() if k != "readback"})
            require("blocked" not in result, result.get("blocked"))
            require(sha256_file(mesh) == result["sha256"], "changed_worker_mesh")
            if not result["quality"]["failures"]:
                check_attempt(attempt, params, result, p.observe(mesh))
                break
            # The worker read back these exact bytes. Pin both isolated files
            # across the next worker invocation and the publication commit.
            rejected = diagnostic(p, target, i)
            rejected.mkdir()
            mesh.rename(p.path(rejected/"volume.rejected"))
            attempt["diagnostic"] = p.relative(rejected)
            write(p.path(rejected/"failure.json"), attempt)
            record = rejected_record(p, target, i, attempt, result, binding, request)
            used += check_attempt(attempt, params, result, record["mesh_sha256"], record["diagnostic"])
            history.append(record)
            require(i == 0, "repair_exhausted")
            size *= .7
        documents = {"request.json": request, "geometry-binding.json": binding,
                     "route.json": dict(plan, attempts=attempts), "quality.json": result["quality"],
                     "readback.json": result["readback"]}
        hashes = {"volume.msh": result["sha256"]}
        for name, data in documents.items():
            write(stage/name, data)
            hashes[name] = digest(data)
        manifest = dict(directory=p.relative(target), sha256=hashes, rejected_attempts=history)
        write(stage/"manifest.json", manifest)
        require(p.observe(stage/"manifest.json") == digest(manifest), "changed_manifest")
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
