"""Parametric, adaptive, multi-grid GCI, regional, and counterfactual CFD study orchestration."""
from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "StudyDAG": (".dag", "StudyDAG"),
    "StudyNode": (".dag", "StudyNode"),
    "apply_ir_patch": (".dag", "apply_ir_patch"),
    "summarize_study_dag": (".dag", "summarize_study_dag"),
    "grid_study_nodes": (".dag", "grid_study_nodes"),
    "study_gci": (".dag", "study_gci"),
    "time_step_nodes": (".dag", "time_step_nodes"),
    "doe_nodes": (".dag", "doe_nodes"),
    "bo_nodes": (".dag", "bo_nodes"),
    "assess_warmstart": (".warmstart", "assess_warmstart"),
    "choose": (".adaptive", "choose"),
    "require_candidate": (".adaptive", "require_candidate"),
    "selection": (".adaptive", "selection"),
    "Pair": (".counterfactuals", "Pair"),
    "check_factor": (".counterfactuals", "check_factor"),
    "compare": (".counterfactuals", "compare"),
    "plan": (".counterfactuals", "plan"),
    "priorities": (".counterfactuals", "priorities"),
    "Constraint": (".experiments", "Constraint"),
    "Goal": (".experiments", "Goal"),
    "Sampling": (".experiments", "Sampling"),
    "propose_next_batch": (".experiments", "propose_next_batch"),
    "screen": (".experiments", "screen"),
    "RegionalStudyPlan": (".regional_study", "RegionalStudyPlan"),
    "evaluate_study": (".regional_study", "evaluate_study"),
    "study_from_plan": (".regional_study", "study_from_plan"),
    "compare_controls": (".revisions", "compare_controls"),
    "contrasts": (".revisions", "contrasts"),
    "derive": (".revisions", "derive"),
    "revise": (".revisions", "revise"),
    "verify_revision": (".revisions", "verify_revision"),
    "Study": (".study", "Study"),
    "Variable": (".study", "Variable"),
    "checked": (".study", "checked"),
    "create": (".study", "create"),
    "digest": (".study", "digest"),
    "load": (".study", "load"),
    "materialize": (".study", "materialize"),
    "prepare": (".study", "prepare"),
    "validate_binding": (".study", "validate_binding"),
    "warm_source": (".study", "warm_source"),
    "calibration": (".study_report", "calibration"),
    "feedback": (".study_report", "feedback"),
    "recommend": (".study_report", "recommend"),
    "report": (".study_report", "report"),
    "sensitivity": (".study_report", "sensitivity"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr_name = _EXPORTS[name]
        mod = importlib.import_module(mod_name, __name__)
        return getattr(mod, attr_name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
