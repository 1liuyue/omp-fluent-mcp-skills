"""Prepare an independent, matched steady iteration-budget study on verified SST grids."""
from pathlib import Path
import tempfile

from ..post.internal_reference import committed
from ..post.network_grid import network_grid_study
from ..project import validate_project_slug
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from .internal_flow import register_flow, sst_spec


def _inputs(run, level, step_digest, iterations):
    project = run.parent.parent
    snapshot = committed(run / "input/spec-snapshot.json", level["snapshot_sha256"])
    raw = snapshot["source_spec"]
    manifest = committed(project / "inputs/input_manifest.json", snapshot["input_manifest_sha256"])
    source = raw["source"]
    files = []
    record = mesh = None
    for entry in manifest["entries"]:
        rel, digest, category = (entry[k] for k in ("rel_path", "sha256", "category"))
        if category not in ("geometry", "prompts", "reference") or rel != f"inputs/{category}/{Path(rel).name}":
            raise ValueError("unexpected_study_input")
        path = resolve_confined_path(project / rel, [project / "inputs" / category], must_exist=True)
        if rel == source["rel_path"] and digest == source["sha256"] == level["mesh_sha256"]:
            mesh = path
        elif rel == "inputs/reference/discretization.json":
            record = committed(path, digest)
        elif category == "prompts" or (category == "geometry" and digest == step_digest):
            files.append((path, category, digest))
        else:
            raise ValueError("unexpected_study_input")
    if (mesh is None or record is None or not any(c == "geometry" for _, c, _ in files)
            or not any(c == "prompts" for _, c, _ in files)):
        raise ValueError("incomplete_study_inputs")
    recipe = record["recipe"]
    grid = record["grid"]
    basis = {k: source[k] for k in ("rel_path", "sha256", "cell_count")}
    if raw != sst_spec(basis, recipe, grid, resources=raw["resources"]):
        raise ValueError("recipe_does_not_reproduce_frozen_settings")
    if type(iterations) is not int or iterations <= recipe["iterations"]:
        raise ValueError("higher_iteration_limit_required")
    recipe["budget_study"] = dict(parent_run=run.name, parent_iterations=recipe["iterations"],
                                  snapshot_sha256=level["snapshot_sha256"], native_sha256=level["native_sha256"])
    recipe["iterations"] = iterations
    raw["solution"]["stages"][0]["iterations"] = iterations
    return raw, dict(mesh=mesh, recipe=recipe, grid=grid, resources=raw["resources"], files=files)


def prepare_network_rerun(runs, native, output, *, iterations, prompt):
    """Only the iteration cap may change. Never copy grants, restart fields or solution artifacts."""
    runs = [Path(r).resolve(strict=True) for r in runs]
    out = Path(output).resolve()
    if (out.exists() or any(p.lower() == "inputs" for p in out.parts)
            or any(out.is_relative_to(r.parent.parent) for r in runs)):
        raise ValueError("independent_new_study_directory_required")
    names = [validate_project_slug(out.name + "-" + size) for size in ("coarse", "medium", "fine")]
    preflight = network_grid_study(runs, native)
    parents = [_inputs(r, row, preflight["step_sha256"], iterations)
               for r, row in zip(runs, preflight["levels"], strict=True)]
    if any(raw["resources"] != parents[0][0]["resources"] for raw, _ in parents):
        raise ValueError("inconsistent_grid_resource_limits")
    task = (Path(prompt).resolve(strict=True), "prompts", sha256_file(Path(prompt)))
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".study-") as tmp:
        staging = Path(tmp) / out.name
        staging.mkdir()
        children = []
        for name, (expected, args) in zip(names, parents, strict=True):
            args["files"].append(task)
            child = Path(register_flow(staging / name, **args)["run_dir"])
            anchor = RunStore(child).verify_spec_snapshot_integrity()
            frozen = committed(child / "input/spec-snapshot.json", anchor["snapshot_file_sha256"])
            if not anchor["ok"] or frozen["source_spec"] != expected:
                raise ValueError("unexpected_rerun_settings")
            children.append(child)
        result = network_grid_study(children, native)
        for before, after in zip(preflight["levels"], result["levels"], strict=True):
            if any(after[k] != before[k] for k in ("mesh_sha256", "native_sha256")):
                raise ValueError("grid_changed_during_staging")
        if out.exists():
            raise FileExistsError(out)
        staging.rename(out)
    return dict(scope="iteration_budget_preparation_only", iterations=iterations, prompt_sha256=task[2],
                resources=parents[0][0]["resources"], mesh_preflight=result,
                runs=[str(out / name / "runs" / name) for name in names])
