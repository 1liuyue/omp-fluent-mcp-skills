"""Bind an explicit three-grid internal-flow campaign to its archived user request."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..eval.holdout import Digest, Plan, _bound
from .workflow_trial import Trial, bind_trial
from ..post.internal_reference import committed
from ..post.network_grid import _network_level, _study
from ..post.transient_flow import _identity
from ..project.manager import verify_live_project
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.spec_compiler import _unique_fields


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Grid(_Strict):
    mesh: str
    native: str
    steady: str


class DesignPin(_Strict):
    path: str
    sha256: Digest
    snapshots: list[Digest] = Field(min_length=3,max_length=3)


class Campaign(_Strict):
    version: Literal[1]
    role: Literal["development", "regression", "blind", "delivery"]
    prompt_sha256: Digest
    grids: list[Grid] = Field(min_length=3, max_length=3)
    time_steps: list[str] = Field(max_length=3)
    trial: Trial | None = None
    design: DesignPin | None = None


def canonical(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)+"\n").encode()


def digest(data):
    return sha256(canonical(data)).hexdigest()


def _snapshot(run):
    if run.parent.name != "runs" or not (run/".evidence/state.db").is_file():
        raise ValueError("existing_project_run_required")
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    src = anchor["spec"]["source"]
    if src["kind"] == "case_data":
        project = run.parent.parent
        for key in ("", "data_"):
            path = resolve_confined_path(project/src[key+"rel_path"], [project/"inputs"], must_exist=True)
            if sha256_file(path) != src[key+"sha256"]:
                raise ValueError("workflow_initial_field_changed")
    if store.has_unresolved_transactions():
        raise ValueError("unresolved_workflow_transaction")
    return anchor


def _prompt(run, pin):
    project = run.parent.parent
    manifest = json.loads((project/"inputs/input_manifest.json").read_bytes(), object_pairs_hook=_unique_fields)
    matches = [r["rel_path"] for r in manifest["entries"] if r["category"] == "prompts" and r["sha256"] == pin]
    if len(matches) != 1:
        raise ValueError("missing_or_ambiguous_frozen_prompt")
    path = resolve_confined_path(project/matches[0], [project/"inputs/prompts"], must_exist=True)
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin or not raw.decode("utf-8-sig").strip():
        raise ValueError("changed_or_empty_workflow_prompt")


def _invariants(spec):
    """Keep the fluid, regimes, port bindings, tolerances and spatial schemes across restart."""
    data = deepcopy(spec)
    for k in ("source", "resource_limits", "figures"):
        data.pop(k, None)
    for k in ("time_mode", "transient_formulation"):
        data["physics"].pop(k, None)
    controls = data["solution"]
    for k in ("pseudo_time_method", "initialization"):
        controls.pop(k, None)
    stage, = controls.pop("stages")
    controls["space"] = {k:stage[k] for k in ("discretization","equations")}
    return data


def _stride(stage):
    return stage.get("batch_time_steps") or stage["transient_monitor"]["batch_time_steps"]


def _clock(specs, steady):
    if not specs:
        return None
    cores = [(spec.get("resource_limits") or {}).get("max_cores") for spec in specs]
    if any(type(n) is not int or n < 1 for n in cores) or len(set(cores)) != 1:
        raise ValueError("shared_transient_core_request_required")
    identity = _identity(specs[0])
    initial = specs[0]["solution"]["stages"][0]
    for index, spec in enumerate(specs):
        src = spec["source"]
        stage, = spec["solution"]["stages"]
        if (src["dimension"] != 3 or src["coord_unit"] != "m" or src.get("scale_factor") not in (1,None)
                or "steady_to_transient" not in src.get("allowed_transitions", [])
                or _invariants(spec) != _invariants(steady) or _identity(spec) != identity):
            raise ValueError("unmatched_steady_to_transient_physics")
        if (not math.isclose(stage["time_step_s"] * 2**index, initial["time_step_s"], rel_tol=1.e-12)
                or stage["num_time_steps"] != initial["num_time_steps"] * 2**index
                or _stride(stage) != _stride(initial) * 2**index
                or stage["transient_monitor"]["mean_abs_tol"] != 0
                or not 0 < stage["transient_monitor"]["mean_rel_tol"] <= .02):
            raise ValueError("invalid_workflow_time_levels")
    src = specs[0]["source"]
    return dict(cas_sha256=src["sha256"], dat_sha256=src["data_sha256"], cells=src["cell_count"])


def match_seed(seed, steady):
    matches = [row for row in steady if all(row[k] == seed[k] for k in ("cas_sha256","dat_sha256","cells"))]
    if len(matches) != 1:
        raise ValueError("missing_or_ambiguous_steady_seed")
    return matches[0]["run_id"]


@dataclass
class Prepared:
    plan: dict
    levels: list
    steady: list[Path]
    clocks: list[Path]
    sources: dict[Path, str]
    native: dict[Path, str]

    def recheck(self, evidence=None):
        if (any(_snapshot(p)["snapshot_file_sha256"] != h for p,h in self.sources.items())
                or any(sha256_file(p) != h for p,h in self.native.items())):
            raise ValueError("campaign_changed_during_review")
        if evidence is not None:
            from ..post.internal_flow import _load
            for key, runs in (("steady",self.steady),("transient",self.clocks)):
                for run,row in zip(runs,evidence[key]["levels"],strict=True):
                    _,_,anchor,receipt,src,job,_ = _load(run)
                    if (src["receipt_sha256"] != row["receipt_sha256"] or job["job_id"] != row["job_id"]
                            or anchor["snapshot_file_sha256"] != row["snapshot_sha256"]
                            or any(receipt[k] != row[k] for k in ("cas_sha256","dat_sha256"))):
                        raise ValueError("solution_changed_during_review")
                    if key == "transient":
                        history = resolve_confined_path(receipt["stages"][0]["time_history_rel_path"],
                                                        [run],must_exist=True)
                        if sha256_file(history) != row["time_history_sha256"]:
                            raise ValueError("time_history_changed_during_review")


def prepare(root, request, pin):
    """Resolve only the explicitly supplied runs. No discovery, grants or solver mutations."""
    raw = committed(Path(request), pin)
    campaign = Campaign.model_validate(raw)
    if type(raw["version"]) is not int or (campaign.role == "blind") != (campaign.trial is not None):
        raise ValueError("blind_workflow_requires_trial_registration")
    root = Path(root).resolve(strict=True)

    def path(value):
        if not value or Path(value).anchor or ".." in Path(value).parts:
            raise ValueError("relative_campaign_paths_required")
        return resolve_confined_path(value, [root], must_exist=True)

    meshes = [path(g.mesh) for g in campaign.grids]
    native = [path(g.native) for g in campaign.grids]
    steady = [path(g.steady) for g in campaign.grids]
    clocks = list(map(path, campaign.time_steps))
    if (len(set(meshes)) != 3 or len(set(native)) != 3
            or len({run.name for run in steady+clocks}) != 3+len(clocks)):
        raise ValueError("duplicate_campaign_member")
    anchors = {p:_snapshot(p) for p in dict.fromkeys(meshes+steady+clocks)}
    for run in meshes:
        _prompt(run, campaign.prompt_sha256)
    levels = [_network_level(m,n,require_core=campaign.design is not None)
              for m,n in zip(meshes,native,strict=True)]
    grid = _study(levels)
    for (_,row), flow in zip(levels, steady, strict=True):
        spec = anchors[flow]["spec"]
        source = spec["source"]
        if (spec["physics"]["time_mode"] != "steady" or spec["regime"]["compressible"]
                or spec["physics"]["energy"] or source["kind"] != "mesh"
                or source["sha256"] != row["mesh_sha256"] or source["cell_count"] != row["cells"]
                or source["dimension"] != 3 or source["coord_unit"] != "m" or source.get("scale_factor") not in (1,None)
                or {k:v for k,v in spec.items() if k not in ("resource_limits","source","figures")} != levels[0][0][0]):
            raise ValueError("unmatched_steady_grid_or_settings")
    primary = anchors[steady[0]]["spec"]
    start = _clock([anchors[p]["spec"] for p in clocks], primary)

    def describe(run):
        a = anchors[run]
        return dict(run_id=run.name, snapshot_sha256=a["snapshot_file_sha256"],
                    physical_sha256=a["physical_sha256"], limits=a["spec"]["resource_limits"])

    trial = None
    if campaign.trial is not None:
        if len(clocks) != 3:
            raise ValueError("three_clock_levels_required_for_blind_trial")
        registry = _bound(path(campaign.trial.plan),campaign.trial.plan_sha256,Plan)
        trial = bind_trial(campaign.trial,registry,anchors[clocks[-1]],digest)
    geometry = levels[0][0][1]
    plan = dict(scope="internal_flow_verification_v1", request_sha256=pin, role=campaign.role,
                prompt_sha256=campaign.prompt_sha256, geometry=geometry, physics=primary["physics"],
                fluid=primary["fluid"], boundaries=primary["boundaries"], mesh_preflight=grid,
                steady=[describe(p) for p in steady], restart=start,
                transient=[dict(describe(p), time_step_s=anchors[p]["spec"]["solution"]["stages"][0]["time_step_s"])
                           for p in clocks],
                checks=["native_mesh","steady_convergence","y_plus","flow_gci","restart","time_step",
                        "relative_rms","long_window","experiment","figures","review"],
                missing_time_levels=3-len(clocks), trial=trial)
    evidence_files = {p:row["native_sha256"] for p,(_,row) in zip(native,levels,strict=True)}
    if campaign.design is not None:
        link = campaign.design
        source = path(link.path)
        design = committed(source,link.sha256)
        controls = [digest(v) for v in design["controls"]]
        if (design["scope"] != "steady_network_design_v1" or design["role"] != campaign.role
                or design["prompt_sha256"] != campaign.prompt_sha256 or design["geometry"] != geometry
                or design["controls_sha256"] != controls or len(controls) != 3
                or link.snapshots != [anchors[p]["snapshot_file_sha256"] for p in meshes]):
            raise ValueError("network_design_mismatch")
        for mesh, control in zip(meshes,controls,strict=True):
            _prompt(mesh,control)
        plan["design"] = dict(sha256=link.sha256,interpretation=design["interpretation"],
                              request_sha256=design["request_sha256"], controls_sha256=controls)
        evidence_files[source] = link.sha256
    return Prepared(plan, levels, steady, clocks,
                    {p:a["snapshot_file_sha256"] for p,a in anchors.items()},evidence_files)
