"""Build three frozen network projects. Publish an index only after all input checks."""
import json
from pathlib import Path

from ..jobs.supervision import check_budget, host_budget_advisory, workstation_slot
from ..meshing.flow_project import prepare as prepare_project
from ..project import validate_project_slug, verify_inputs_integrity
from ..store import RunStore, sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .network_design import design
from .workflow import _prompt, _snapshot, canonical, digest


def _save(path, data):
    with path.open("xb") as stream:
        stream.write(canonical(data))
    if sha256_file(path) != digest(data):
        raise ValueError("design_record_changed")


def _check(project, plan, index):
    run = project/"runs"/project.name
    anchor = _snapshot(run)
    _prompt(run,plan["prompt_sha256"])
    _prompt(run,plan["controls_sha256"][index])
    inputs = verify_inputs_integrity(project)
    record = json.loads((project/"inputs/reference/discretization.json").read_bytes())
    src = anchor["spec"]["source"]
    if (inputs["verdict"] != MECHANICAL_MAX_VERDICT.value or record["grid"]["geometry"] != plan["geometry"]
            or record["grid"]["cell_count"] != src["cell_count"] or record["mesh_sha256"] != src["sha256"]
            or sha256_file(project/src["rel_path"]) != src["sha256"]
            or RunStore(run).get_active_grant() or RunStore(run).get_kv("solve_job")):
        raise ValueError("unverified_network_project")
    return dict(mesh_sha256=src["sha256"], cells=src["cell_count"],
                snapshot_sha256=anchor["snapshot_file_sha256"], physical_sha256=anchor["physical_sha256"])


def _build(root, item, request, folder):
    plan = item.plan
    limits = plan["controls"][0]["resources"]
    prefix = validate_project_slug(folder.name)
    if folder.name != prefix or any((p/"project.json").is_file() for p in folder.parents):
        raise ValueError("separate_network_workspace_required")
    names = [validate_project_slug(prefix+"-"+label) for label in ("coarse","medium","fine")]
    grids, records = [], []
    with workstation_slot(max_slots=1,reserve_cores=1,reserve_ram_gb=limits["max_ram_gb"]):
        check_budget(folder.parent,limits,0,admission=True,cell_count=plan["controls"][0]["max_cells"])
        folder.mkdir()
        _save(folder/"design.json",plan)
        for i,name in enumerate(names):
            item.check(root)
            controls = plan["controls"][i]
            check_budget(folder,limits,0,admission=True,cell_count=controls["max_cells"])
            config = folder/(name+".json")
            _save(config,controls)
            project = folder/name
            prepare_project(config,project,step=item.step,prompt=item.prompt)
            record = _check(project,plan,i)
            check_budget(folder,limits,0)
            native = folder/(name+"-native.json")
            run_rel = (project/"runs"/name).relative_to(root).as_posix()
            grids.append(dict(mesh=run_rel,steady=run_rel,native=native.relative_to(root).as_posix()))
            records.append(record)
        item.check(root)
        if (sha256_file(request) != plan["request_sha256"] or sha256_file(folder/"design.json") != digest(plan)
                or any(_check(folder/name,plan,i) != records[i] for i,name in enumerate(names))):
            raise ValueError("changed_during_network_build")
        link = dict(path=(folder/"design.json").relative_to(root).as_posix(),sha256=digest(plan),
                    snapshots=[r["snapshot_sha256"] for r in records])
        index = dict(version=1,role=plan["role"],prompt_sha256=plan["prompt_sha256"],
                     grids=grids,time_steps=[],design=link)
        _save(folder/"campaign.json",index)
    return dict(status="prepared", plan_sha256=digest(plan), campaign_sha256=digest(index),
                campaign=index, frozen=records, next_action="mesh-check", physical_verdict=Verdict.UNKNOWN.value)


def network_setup(action, request, root, request_sha256, *, output, plan_sha256):
    if action == "design" and (output is not None or plan_sha256 is not None):
        raise ValueError("unexpected_design_arguments")
    if action == "build" and (not output or not plan_sha256):
        raise ValueError("new_folder_and_design_pin_required")
    item = design(root,Path(request),request_sha256)
    plan = item.plan
    if action == "design":
        first = plan["controls"][0]
        advisory = host_budget_advisory(root,first["resources"],cell_count=first["max_cells"])
        return dict(status="designed",plan=plan,plan_sha256=digest(plan),
                    host_advisory=advisory,physical_verdict=Verdict.UNKNOWN.value)
    if digest(plan) != plan_sha256:
        raise ValueError("workflow_design_changed")
    return _build(root,item,Path(request),output)
