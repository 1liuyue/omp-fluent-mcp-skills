"""Match final swept-duct fields to their grids and compare like-for-like signed responses."""
from __future__ import annotations

import math
from pathlib import Path

from ..tx.case_spec_ir import is_finite_number
from ..verdicts import Verdict
from .bend_grid import verified_bend_grids
from .bend_probes import BendSurvey
from .internal_reference import committed
from .network_flow import _compare, _observe
from .velocity_probes import _read_components

_UNKNOWN = Verdict.UNKNOWN.value
_DROP = "drop_pa:feed:discharge"
_FLOW = "discharge_kg_s:discharge"


def _surveys(pairs, files):
    if len(files) != 3:
        raise ValueError("three_pinned_bend_surveys_required")
    plans = []
    reference = None
    for (((_, frame), mesh), _), (path, pin) in zip(pairs, files, strict=True):
        survey = BendSurvey.model_validate(committed(Path(path), pin))
        if survey.snapshot_sha256 != mesh["snapshot_sha256"] or survey.frame.model_dump() != frame:
            raise ValueError("unmatched_survey_snapshot_or_frame")
        definition = survey.model_dump(exclude={"snapshot_sha256"})
        if plans and definition != reference:
            raise ValueError("different_survey_stations_or_components")
        reference = definition
        plans.append((survey.compile(), pin))
    return plans


def _local_changes(readings):
    # A terminal field alone cannot bound iteration error at a point.
    if len(readings) != 3:
        raise ValueError("incomplete_velocity_levels")
    names = readings[0]["points"].keys()
    if not names or any(r["points"].keys() != names for r in readings):
        raise ValueError("incomplete_velocity_levels")
    quantities = {}
    for name in names:
        samples = [r["points"][name] for r in readings]
        values = [p["value"] for p in samples]
        if (len({p["definition_sha256"] for p in samples}) != 1 or any(p["unit"] != "m/s" for p in samples)
                or not all(is_finite_number(v) for v in values)):
            raise ValueError("inconsistent_velocity_definition_or_value")
        delta = abs(values[1]-values[2])
        relative = delta/abs(values[2]) if values[2] else None
        if not math.isfinite(delta) or relative is not None and not math.isfinite(relative):
            raise ValueError("nonfinite_velocity_difference")
        quantities[name] = dict(terminal_m_s=values, medium_fine_absolute_m_s=delta,
                                medium_fine_relative=relative, gci=None, verdict=_UNKNOWN,
                                blockers=["missing_local_iteration_history"])
    return dict(scope="terminal_velocity_sensitivity_only", levels=readings, quantities=quantities)


def _pressure_study(rows, ratios):
    # One prescribed inlet and one exit constrain total discharge. Retain it for conservation only.
    profiles = []
    for row in rows:
        values = row["terminal"]
        if (type(row["requested_cores"]) is not int or row["requested_cores"] < 1
                or set(values) != {_DROP, _FLOW} or values.keys() != row["window"]["ranges"].keys()
                or not is_finite_number(values[_FLOW]) or values[_FLOW] <= 0
                or not is_finite_number(row["window"]["ranges"][_FLOW]) or row["window"]["ranges"][_FLOW] < 0):
            raise ValueError("invalid_bend_port_quantities")
        backflow = row["outlet_backflow_kg_s"]
        if (set(backflow) != {"discharge"} or not is_finite_number(backflow["discharge"])
                or backflow["discharge"] < 0):
            raise ValueError("unverified_bend_backflow")
        blockers = row["blockers"].copy()
        if backflow["discharge"] > 0:
            blockers.append("outlet_backflow")
        profiles.append(dict(blockers=blockers, requested_cores=row["requested_cores"],
                             terminal={_DROP:values[_DROP]}, window=dict(ranges={_DROP:row["window"]["ranges"][_DROP]})))
    report = _compare(profiles, ratios)
    report.update(scope="steady_bend_pressure_sensitivity", levels=rows,
                  pressure_grid_independence=report["grid_independence"],
                  grid_independence=_UNKNOWN, physical_verdict=_UNKNOWN)
    return report


def bend_flow_study(runs, native, solutions, *, surveys=None):
    if not len(runs) == len(native) == len(solutions) == 3:
        raise ValueError("three_grid_and_solution_pairs_required")
    if any(Path(a).resolve(strict=True) != Path(b).resolve(strict=True) for a,b in zip(runs, solutions, strict=True)):
        raise ValueError("bend_requires_original_runs")
    preflight, pairs = verified_bend_grids(runs, native)
    plans = _surveys(pairs, surveys) if surveys is not None else None
    rows = [_observe(level, run, bend_grid=grid) for (level, grid),run in zip(pairs, solutions, strict=True)]
    report = _pressure_study(rows, preflight["ratios"])
    report["mesh_preflight"] = preflight
    report["local_velocity"] = None
    if plans:
        readings = [_read_components(run, row, plan, pin)
                    for run,row,(plan,pin) in zip(solutions, rows, plans, strict=True)]
        report["local_velocity"] = _local_changes(readings)
    return report
