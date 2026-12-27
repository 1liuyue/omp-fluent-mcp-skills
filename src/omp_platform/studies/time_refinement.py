"""Materialize a verified transient study proposal in a new sibling, without a grant."""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile

from ..post.transient_flow import _identity, time_step_study
from ..project import init_project, init_project_run, register_input_file, validate_project_slug
from ..security import atomic_write_text, resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.simulation_spec import normalize_project


def _tighter_criteria(criteria, factor):
    if type(factor) not in (int, float) or not math.isfinite(factor) or factor <= 1 or not criteria:
        raise ValueError("need_nonempty_criteria_and_tightening_factor_above_one")
    limits = {}
    for key, value in criteria.items():
        if (type(value) not in (int, float) or not math.isfinite(value)
                or not 0 < value/factor < value):
            raise ValueError("unresolved_tightened_residual")
        limits[key] = value/factor
    return limits


def prepare_time_level(parent_run, project_slug, *, extend_stride=None, blocks=None,
                       tighten_residuals=None):
    """Use the original common initial pair even when the previous time level converged."""
    name = validate_project_slug(project_slug)
    run = Path(parent_run).resolve(strict=True)
    if run.parent.name != "runs" or any(part.casefold() == "inputs" for part in run.parts):
        raise ValueError("expected_project_run_outside_immutable_inputs")
    if tighten_residuals is not None:
        if extend_stride is not None or blocks is not None:
            raise ValueError("residual_trial_must_keep_time_controls")
        from ..post.transient_controls import _read, _validate_clock
        control = _read(run)
        _validate_clock(control)
        parent = control.evidence
        criteria = _tighter_criteria(control.criteria, tighten_residuals)
    else:
        study = time_step_study([run], extend_stride=extend_stride, blocks=blocks)
        parent = study["levels"][0]
    project = run.parent.parent
    root = project.parent
    destination = root / name
    if destination.exists():
        raise ValueError("project_exists")
    anchor = RunStore(run).verify_spec_snapshot_integrity()
    if not anchor["ok"] or anchor["snapshot_file_sha256"] != parent["snapshot_sha256"]:
        raise ValueError("parent_snapshot_changed")
    from ..post.internal_reference import committed
    raw = committed(run / "input/spec-snapshot.json", parent["snapshot_sha256"])["source_spec"]
    raw["project_slug"] = name
    if tighten_residuals is not None:
        expected = deepcopy(anchor["spec"])
        expected["solution"]["residual_criteria"] = criteria
        raw["solution"]["residual_criteria"] = criteria
        action = f"Residual limits divided by {tighten_residuals:g}"
    else:
        raw["solution"]["stages"] = [study["proposed_stage"]]
        action = "Time refinement"
    raw["origin"] = f"{action} from {parent['snapshot_sha256']} receipt {parent['receipt_sha256']}"
    src = anchor["spec"]["source"]
    with tempfile.TemporaryDirectory(dir=root, prefix=".time-study-") as tmp:
        target = Path(init_project(tmp, name, title="Transient internal flow")["project_dir"])
        for key in ("", "data_"):
            path = resolve_confined_path(project / src[key + "rel_path"], [project / "inputs"], must_exist=True)
            if sha256_file(path) != src[key + "sha256"]:
                raise ValueError("parent_initial_field_changed")
            item = register_input_file(target, path, category="geometry")
            if item["sha256"] != src[key + "sha256"]:
                raise ValueError("changed_during_registration")
            raw["source"][key + "rel_path"] = item["rel_path"]
        normalized, _ = normalize_project(raw)
        if tighten_residuals is not None:
            if normalized != expected:
                raise ValueError("residual_trial_changed_other_controls")
        elif _identity(normalized) != _identity_with_proposal(anchor["spec"], study["proposed_stage"]):
            raise ValueError("time_study_physics_changed")
        atomic_write_text(target / "project.json", json.dumps(raw, indent=2, allow_nan=False))
        target.rename(destination)
    return init_project_run(destination, decision=raw["origin"], run_id=name)


def _identity_with_proposal(spec, proposed):
    solution = dict(spec["solution"], stages=[dict(proposed)])
    solution["stages"][0].pop("monitor", None)
    return _identity(dict(spec, solution=solution))
