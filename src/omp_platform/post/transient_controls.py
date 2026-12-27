"""Paired replay of isothermal port histories with one declared control change."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import math

from ..convergence.sampling import sampling_diagnostics
from ..convergence.transient import compute_time_series_stats, time_reached
from ..tx.case_spec_ir import is_finite_number
from ..verdicts import Verdict
from .internal_flow import _load
from .transient_flow import _differences, _observe_loaded


@dataclass
class _Control:
    identity: dict
    observed: dict
    cores: int
    criteria: dict
    stride: int
    rows: list
    evidence: dict


def _responses(batch, keys):
    """Split is the instantaneous share of net discharge, then averaged in time."""
    values = {k: batch["metrics"][k] for k in keys}
    outlets = {k.split(":", 1)[1]: -v for k, v in values.items() if k.startswith("mass_flow_kg_s:")}
    if not outlets or not all(math.isfinite(v) and v > 0 for v in outlets.values()):
        raise ValueError("invalid_net_outlet_flow")
    if len(outlets) > 1:
        total = math.fsum(outlets.values())
        values.update({f"split:{k}": v / total for k, v in outlets.items()})
    return dict(step=batch["total_steps_completed"], time_s=batch["flow_time_s"], metrics=values)


def _read(path):
    loaded = _load(path)
    identity, readback, stage, evidence = _observe_loaded(loaded)
    spec, receipt = loaded[2]["spec"], loaded[3]
    if evidence["unconverged_steps"] or not evidence["sufficient_duration"]:
        raise ValueError("insufficient_control_evidence")
    settings = deepcopy(readback)
    criteria = identity["solution"].pop("residual_criteria")
    reported = settings["controls"].pop("residual_criteria")
    if (not criteria or criteria.keys() != reported.keys()
            or any(not is_finite_number(v) or v <= 0 or reported[k]["monitor"] is not True
                   or reported[k]["check_convergence"] is not True
                   or reported[k]["absolute_criteria"] != v for k, v in criteria.items())):
        raise ValueError("unverified_residual_limits")
    tm = stage["transient_monitor"]
    stride = stage.get("batch_time_steps") or tm["batch_time_steps"]
    rows = [_responses(r, evidence["sampling"]) for r in receipt["stages"][0]["batches"]
            if time_reached(r["flow_time_s"], tm["burn_in_time_s"])]
    evidence["resource_limits"] = spec["resource_limits"]
    for key in rows[0]["metrics"]:
        if key.startswith("split:"):
            evidence["sampling"][key] = sampling_diagnostics(
                [r["time_s"] for r in rows], [r["metrics"][key] for r in rows],
                turnover_s=evidence["turnover_s"], tolerance=tm["mean_rel_tol"])
    return _Control(identity, settings, spec["resource_limits"]["max_cores"], criteria, stride, rows, evidence)


def _validate_clock(run):
    e = run.evidence
    if (type(run.cores) is not int or run.cores <= 0
            or not is_finite_number(e["time_step_s"]) or e["time_step_s"] <= 0
            or not run.rows or not run.rows[0]["metrics"]
            or len(run.rows) < 8 or len(run.rows) != e["active_samples"]
            or type(run.stride) is not int or run.stride <= 0
            or run.rows[-1]["step"] != e["steps"]):
        raise ValueError("invalid_control_window")
    first = run.rows[0]["step"]
    for index, row in enumerate(run.rows):
        if (type(row["step"]) is not int or row["step"] <= 0 or row["step"] != first + index * run.stride
                or not math.isclose(row["time_s"], row["step"] * e["time_step_s"], rel_tol=1e-10)
                or row["metrics"].keys() != run.rows[0]["metrics"].keys()):
            raise ValueError("inconsistent_sample_clock_or_quantities")


def _check_pair(a, b, factor):
    if factor not in ("cores", "residuals", "window"):
        raise ValueError("unsupported_control_factor")
    for run in (a, b):
        _validate_clock(run)
    if (a.observed != b.observed or a.evidence["time_step_s"] != b.evidence["time_step_s"]
            or a.rows[0]["step"] != b.rows[0]["step"]
            or (a.cores != b.cores) != (factor == "cores")
            or (a.criteria != b.criteria) != (factor == "residuals")):
        raise ValueError("confounded_controls")
    if factor == "residuals" and (a.criteria.keys() != b.criteria.keys()
                                  or any(b.criteria[k] >= v for k, v in a.criteria.items())):
        raise ValueError("expected_tighter_limits_on_all_equations")
    if factor == "window":
        if (b.rows[-1]["step"] <= a.rows[-1]["step"] or b.stride >= a.stride
                or a.stride % b.stride or (b.rows[-1]["step"] - b.rows[0]["step"]) % a.stride):
            raise ValueError("need_longer_window_with_nested_sampling")
    elif a.stride != b.stride or a.evidence["steps"] != b.evidence["steps"]:
        raise ValueError("different_sampling_or_duration")
    fixed = []
    for run in (a, b):
        identity = deepcopy(run.identity)
        tm = identity["solution"]["stages"][0]["transient_monitor"]
        if factor == "window":
            for key in ("burn_in_time_s", "min_samples", "min_window_s"):
                tm.pop(key, None)
        fixed.append(identity)
    if fixed[0] != fixed[1]:
        raise ValueError("changed_source_or_controls")
    policy = fixed[0]["solution"]["stages"][0]["transient_monitor"]
    if policy["mean_abs_tol"] != 0 or not 0 < policy["mean_rel_tol"] < 1:
        raise ValueError("relative_tolerance_required")
    return policy["mean_rel_tol"]


def _summary(rows):
    out = {}
    for key in sorted(rows[0]["metrics"]):
        result = compute_time_series_stats(rows, key)
        mean, rms = result["time_mean"], result["rms_fluctuation"]
        if not math.isfinite(mean) or not math.isfinite(rms):
            raise ValueError("nonfinite_control_statistic")
        out[key] = dict(mean=mean, rms=rms)
    return dict(start_s=rows[0]["time_s"], end_s=rows[-1]["time_s"], samples=len(rows),
                interval_s=rows[1]["time_s"] - rows[0]["time_s"], metrics=out)


def _effect(left, right, tolerance):
    delta = _differences(left["metrics"], right["metrics"])
    for k, d in delta.items():
        # Two exactly flat samples carry no relative fluctuation evidence.
        if all(w["metrics"][k]["rms"] <= 32 * math.ulp(w["metrics"][k]["mean"]) for w in (left, right)):
            d["rms_relative"] = None
    result = dict(differences=delta)
    for key in ("mean", "rms_relative"):
        known = {k: d[key] for k, d in delta.items() if d[key] is not None}
        worst = max(known, key=known.get) if known else None
        result[key] = dict(worst=worst, max_change=known.get(worst),
                           unresolved=sorted(set(delta) - set(known)),
                           within_limit=bool(known) and len(known) == len(delta) and known[worst] <= tolerance)
    return result


def _evidence(run):
    keys = ("run_id", "snapshot_sha256", "receipt_sha256", "time_history_sha256", "cas_sha256",
            "dat_sha256", "time_step_s", "steps", "iterations", "single_iteration_steps",
            "reversal_batches", "terminal_backflow_kg_s", "observed_turnovers", "balance",
            "resource_limits", "sampling")
    return dict(**{k: run.evidence[k] for k in keys}, residual_criteria=run.criteria,
                requested_cores=run.cores, stride_steps=run.stride)


def _paired(a, b, factor):
    tol = _check_pair(a, b, factor)
    windows = {"baseline": _summary(a.rows)}
    comparisons = {}
    if factor == "window":
        # Use only observed samples. A denser output schedule may change the
        # trajectory, so isolate it before comparing rates within one record.
        stride = a.stride // b.stride
        short = b.rows[:1 + (len(a.rows) - 1) * stride]
        common = short[::stride]
        windows.update(common=_summary(common), dense_short=_summary(short),
                       sparse_long=_summary(b.rows[::stride]), dense_long=_summary(b.rows))
        for effect, left, right in (
            ("matched_replay", "baseline", "common"),
            ("sampling_short", "common", "dense_short"),
            ("sampling_long", "sparse_long", "dense_long"),
            ("duration_sparse", "common", "sparse_long"),
            ("duration_dense", "dense_short", "dense_long"),
        ):
            comparisons[effect] = _effect(windows[left], windows[right], tol)
    else:
        common = b.rows
        windows["trial"] = _summary(common)
        comparisons[factor] = _effect(windows["baseline"], windows["trial"], tol)
    max_point_delta = {k: max(abs(x["metrics"][k] - y["metrics"][k])
                              for x, y in zip(a.rows, common, strict=True))
                       for k in a.rows[0]["metrics"]}
    return dict(scope="paired_port_sensitivity", factor=factor, relative_tolerance=tol,
                source_sha256=a.identity["source"]["sha256"],
                data_sha256=a.identity["source"]["data_sha256"],
                baseline=_evidence(a), trial=_evidence(b), windows=windows, comparisons=comparisons,
                max_absolute_difference_at_common_times=max_point_delta,
                long_window_verdict=Verdict.UNKNOWN.value, grid_independence=Verdict.UNKNOWN.value)


def compare_controls(baseline, trial, *, factor):
    """Compare two completed runs. A paired effect cannot establish convergence."""
    return _paired(_read(baseline), _read(trial), factor)
