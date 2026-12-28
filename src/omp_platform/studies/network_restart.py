"""Freeze three time levels from one verified steady pair without starting a worker."""
from copy import deepcopy
import math
from pathlib import Path
import shutil
from typing import Literal

from pydantic import Field

from ..eval.holdout import Digest
from ..post.internal_flow import _load
from ..post.internal_reference import committed
from ..post.network_flow import _observe
from ..project import init_project, init_project_run, register_input_file, validate_project_slug
from ..security import atomic_write_text, resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.permissions import required_solve_actions
from ..tx.simulation_spec import normalize_project
from ..verdicts import Verdict
from .network_build import _save
from .network_design import Source
from .workflow import _Strict, _clock, _snapshot, canonical, digest, match_seed, prepare


class Clock(_Strict):
    time_step_s: float = Field(gt=0)
    stride: int = Field(gt=0)
    burn_in_intervals: int = Field(gt=0)
    window_intervals: int = Field(ge=7)
    max_iter_per_step: int = Field(gt=0)
    mean_rel_tol: float = Field(gt=0, le=.02)


class Restart(_Strict):
    version: Literal[1]
    campaign: Source
    seed_run_id: str
    receipt_sha256: Digest
    mode: Literal["converged", "diagnostic", "startup_reversal"]
    clock: Clock
    max_cores: int | None = Field(default=None, gt=0)


def _stages(clock, steady, mesh):
    feeds = [mesh["port_areas"][steady["bindings"][k]["zone"]]["area_m2"] * bc["velocity_m_s"]
             for k, bc in steady["boundaries"].items() if bc["kind"] == "velocity-inlet"]
    if not feeds or not all(math.isfinite(rate) and rate > 0 for rate in feeds):
        raise ValueError("invalid_network_inflow")
    turnover = mesh["volume_m3"] / math.fsum(feeds)
    dt = clock.time_step_s
    interval = dt * clock.stride
    burn = interval * clock.burn_in_intervals
    span = interval * clock.window_intervals
    if (not all(math.isfinite(x) and x > 0 for x in (turnover, dt/4, span, burn, burn+span))
            or burn+span <= burn or burn+span-interval == burn+span or burn < turnover or span < 2*turnover):
        raise ValueError("insufficient_or_invalid_physical_window")
    base, = steady["solution"]["stages"]
    if base.get("relaxation") or base.get("boundary_updates"):
        raise ValueError("unsupported_steady_stage_changes")
    stages = []
    for factor in (1, 2, 4):
        stride = clock.stride * factor
        monitor = dict(batch_time_steps=stride, burn_in_time_s=burn, min_window_s=span,
                       min_samples=clock.window_intervals+1, mean_rel_tol=clock.mean_rel_tol,
                       mean_abs_tol=0., port_statistics="flow-and-pressure")
        stages.append(dict(time_mode="transient", time_step_s=dt/factor,
                           num_time_steps=stride*(clock.burn_in_intervals+clock.window_intervals),
                           max_iter_per_step=clock.max_iter_per_step, monitor=None, transient_monitor=monitor,
                           discretization=base["discretization"], equations=base["equations"]))
    return stages, dict(estimated_turnover_s=turnover, sample_interval_s=interval,
                        burn_in_s=burn, window_s=span, samples=monitor["min_samples"],
                        planned_five_blocks=span >= 10*turnover and clock.window_intervals >= 35)


def _select(rows, request, role):
    selected, = [row for row in rows if row["run_id"] == request.seed_run_id]
    if selected["receipt_sha256"] != request.receipt_sha256 or match_seed(selected, rows) != request.seed_run_id:
        raise ValueError("restart_receipt_changed")
    backflow = selected["outlet_backflow_kg_s"]
    if not backflow or any(type(x) not in (int,float) or x != 0. for x in backflow.values()):
        raise ValueError("unresolved_outlet_backflow")
    if request.mode == "converged":
        if selected["stop"] != "converged" or selected["blockers"]:
            raise ValueError("steady_seed_not_converged")
    elif role not in ("development","regression"):
        raise ValueError("unsafe_diagnostic_seed")
    elif request.mode == "diagnostic":
        if selected["stop"] != "iteration_limit" or selected["blockers"] != ["steady_iteration_limit"]:
            raise ValueError("unsafe_diagnostic_seed")
    elif (selected["stop"] != "converged" or selected["blockers"] != ["flow_warnings"]
          or selected["transition_review"]["action"] != "retain_monitored_steady_result"):
        raise ValueError("unresolved_startup_warning")
    return selected


def _check_history(stage, seed):
    if "flow_warnings" not in seed["blockers"]:
        return
    first, *rest = stage["batches"]
    windows = seed["long_window_review"]["windows"]
    if (stage["pathology"] != [first["pathology"]] or set(first["pathology"]) != {"reversed_flow"}
            or any(b["pathology"] or b["window_reset"] for b in rest)
            or len(windows) != 2 or windows[0]["start"] <= first["last"]["iter"]
            or any(w["warnings"] or w["mass_failure_batches"] or w["signals"] for w in windows)):
        raise ValueError("unresolved_startup_warning")


def _pair(run, seed):
    _,store,anchor,receipt,source,job,_ = _load(run)
    if ((store.get_recovery_state() or {}).get("halted") or job["job_id"] != seed["job_id"]
            or source["receipt_sha256"] != seed["receipt_sha256"]
            or anchor["snapshot_file_sha256"] != seed["snapshot_sha256"]
            or any(receipt[k] != seed[k] for k in ("cas_sha256", "dat_sha256"))):
        raise ValueError("steady_solution_changed")
    _check_history(receipt["stages"][0], seed)
    artifacts = {a["role"]: a for a in store.list_artifacts() if not a["pruned"]}
    pair = {}
    for key,role,field in (("", "final_case", "cas_sha256"), ("data_", "final_data", "dat_sha256")):
        path = resolve_confined_path(artifacts[role]["rel_path"], [run], must_exist=True)
        if sha256_file(path) != seed[field]:
            raise ValueError("unverified_initial_pair")
        pair[key] = (path, seed[field])
    return pair


def _freeze(folder, name, original, stage, pair, origin):
    raw = deepcopy(original)
    raw.update(project_slug=name, origin=origin)
    raw["physics"].update(time_mode="transient", transient_formulation="second-order-implicit")
    raw["solution"].pop("pseudo_time_method", None)
    raw["solution"].update(initialization="resume", stages=[stage])
    raw["source"].update(kind="case_data", allowed_transitions=["steady_to_transient"])
    project = Path(init_project(folder,name,title="Transient network")["project_dir"])
    for key,(path,pin) in pair.items():
        item = register_input_file(project,path,category="geometry")
        if item["sha256"] != pin:
            raise ValueError("changed_during_restart_registration")
        raw["source"][key+"rel_path"] = item["rel_path"]
        raw["source"][key+"sha256"] = pin
    normalized, _ = normalize_project(raw)
    atomic_write_text(project/"project.json",canonical(raw).decode())
    init_project_run(project,decision=origin,run_id=name)
    run = project/"runs"/name
    anchor = _snapshot(run)
    store = RunStore(run)
    if (anchor["spec"] != normalized or store.get_active_grant() or store.get_kv("solve_job")
            or store.list_transactions()):
        raise ValueError("unexpected_restart_state")
    return run, anchor


def _space(folder, minimum, pair, remaining):
    size = sum(path.stat().st_size for path,_ in pair.values())
    if shutil.disk_usage(folder).free < minimum*1e9 + remaining*size:
        raise ValueError("insufficient_restart_storage")


def restart(root, request, request_pin, plan_pin, output):
    from .workflow_bundle import _destination

    raw = committed(Path(request), request_pin)
    cfg = Restart.model_validate(raw)
    if type(raw["version"]) is not int or not plan_pin or output is None:
        raise ValueError("restart_requires_version_plan_and_new_output")
    path = cfg.campaign.resolve(root)
    parent = prepare(root, path, cfg.campaign.sha256)
    if parent.clocks or digest(parent.plan) != plan_pin:
        raise ValueError("original_steady_plan_required")
    folder = _destination(root,output,{p.parent.parent for p in parent.sources},verify=False)
    prefix = validate_project_slug(folder.name)
    names = [validate_project_slug(prefix+"-dt"+str(n)) for n in (1,2,4)]
    if (prefix != folder.name or any((p/"project.json").is_file() for p in folder.parents)
            or set(names) & {p.name for p in parent.sources}):
        raise ValueError("isolated_restart_folder_required")
    rows = [_observe(level, run, transition=True)
            for level,run in zip(parent.levels,parent.steady,strict=True)]
    seed = _select(rows, cfg, parent.plan["role"])
    i = rows.index(seed)
    source = parent.steady[i]
    pair = _pair(source,seed)
    original = committed(source/"input/spec-snapshot.json", seed["snapshot_sha256"])["source_spec"]
    steady = _snapshot(source)["spec"]
    stages, timing = _stages(cfg.clock, steady, parent.levels[i][1])
    # A change in partition count belongs to a fresh, pinned family of three runs.
    limits = steady["resource_limits"].copy()
    if cfg.max_cores is not None:
        if cfg.max_cores > limits["max_cores"]:
            raise ValueError("restart_exceeds_seed_core_limit")
        limits["max_cores"] = cfg.max_cores
        original = dict(original, resources={**original["resources"], "max_cores": cfg.max_cores})
    minimum = limits["min_free_disk_gb"]
    _space(folder.parent,minimum,pair,3)
    campaign = committed(path,cfg.campaign.sha256)
    origin = f"{cfg.mode} restart from {source.name} receipt {cfg.receipt_sha256} request {request_pin}"
    folder.mkdir()
    children = {}
    for n,(name,stage) in enumerate(zip(names, stages, strict=True)):
        _space(folder,minimum,pair,3-n)
        child,anchor = _freeze(folder,name,original,stage,pair,origin)
        if anchor["spec"]["resource_limits"] != limits:
            raise ValueError("restart_resource_limits_changed")
        campaign["time_steps"].append(child.relative_to(root).as_posix())
        children[child] = anchor
    start = _clock([a["spec"] for a in children.values()],steady)
    if (match_seed(start,rows) != source.name or sha256_file(request) != request_pin
            or sha256_file(path) != cfg.campaign.sha256 or _pair(source,seed) != pair):
        raise ValueError("changed_during_restart")
    parent.recheck()
    snapshots = {}
    for run,a in children.items():
        store = RunStore(run)
        if (_snapshot(run)["snapshot_file_sha256"] != a["snapshot_file_sha256"]
                or store.get_active_grant() or store.get_kv("solve_job") or store.list_transactions()):
            raise ValueError("restart_snapshot_changed")
        snapshots[run.name] = a["snapshot_file_sha256"]
    _space(folder,minimum,pair,0)
    report = dict(mode=cfg.mode, request_sha256=request_pin, parent_plan_sha256=plan_pin,
                  seed_run_id=source.name, receipt_sha256=cfg.receipt_sha256,
                  transition_review=seed["transition_review"], seed_blockers=seed["blockers"],
                  initial=start, clock=timing, seed_max_cores=steady["resource_limits"]["max_cores"],
                  transient_limits=limits,
                  snapshots=snapshots, campaign_sha256=digest(campaign),
                  required_actions=required_solve_actions(anchor["spec"],delivery=True))
    _save(folder/"restart.json",report)
    _save(folder/"campaign.json",campaign)
    return dict(status="prepared",**report,next_action="plan",physical_verdict=Verdict.UNKNOWN.value)
