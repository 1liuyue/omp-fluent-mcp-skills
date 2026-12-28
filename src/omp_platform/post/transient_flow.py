"""Read-only time refinement study for warm-started, constant-density internal flows."""
from __future__ import annotations

from copy import deepcopy
from itertools import combinations
import math
import statistics

from ..convergence.transient import compute_time_series_stats, time_reached
from ..convergence.sampling import sampling_diagnostics
from ..convergence.transient_metrics import port_metrics, port_zones, stats_window
from ..tx.case_spec_ir import is_finite_number
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .internal_flow import _load
from .port_fields import check_terminal_ports
from .solve_evidence import evidence_check
from .trn_parser import parse_transient_trn

_COMPLETE = MECHANICAL_MAX_VERDICT.value
_UNKNOWN = Verdict.UNKNOWN.value


def _identity(spec):
    """Hold the pair of initial fields, physics, controls and monitor fixed across levels."""
    settings = deepcopy(spec)
    source = settings["source"]
    if (source["kind"] != "case_data" or not source.get("data_sha256")
            or settings["solution"]["initialization"] != "resume"
            or settings["regime"]["compressible"] or settings["physics"]["energy"]
            or settings.get("udf") or settings.get("study_point")
            or len(settings["solution"]["stages"]) != 1):
        raise ValueError("requires_single_isothermal_restart")
    for key in ("resource_limits", "figures"):
        settings.pop(key, None)
    for key in ("rel_path", "data_rel_path"):
        source.pop(key, None)
    stage, = settings["solution"]["stages"]
    monitor = stage.get("transient_monitor") or {}
    if (monitor.get("port_statistics") != "flow-and-pressure" or stage.get("boundary_updates")
            or spec["physics"].get("time_mode") != "transient"
            or spec["physics"].get("transient_formulation") != "second-order-implicit"
            or stage.get("transient_formulation", "second-order-implicit") != "second-order-implicit"):
        raise ValueError("requires_second_order_port_statistics")
    for key in ("time_step_s", "num_time_steps", "iterations", "batch_time_steps"):
        stage.pop(key, None)
    monitor.pop("batch_time_steps", None)
    return settings


def _schedule(cfg, *, refine, turnover, stride, blocks=None):
    """Propose one new immutable run. Never mutate an active transaction or transfer a grant."""
    stage = deepcopy(cfg)
    for k in ("batch_time_steps", "iterations"):
        stage.pop(k, None)
    tm = stage["transient_monitor"]
    batch = cfg.get("batch_time_steps") or tm["batch_time_steps"]
    dt = cfg["time_step_s"]
    if blocks is not None and (refine or type(blocks) is not int or blocks < 2):
        raise ValueError("blocks_require_extension_and_at_least_two_blocks")
    if refine:
        stage["time_step_s"] = dt / 2
        stage["num_time_steps"] *= 2
        tm["batch_time_steps"] = batch * 2
    else:
        if type(stride) is not int or stride <= 0:
            raise ValueError("positive_integer_sample_stride_required")
        interval = stride * dt
        burn_in = max(tm.get("burn_in_time_s", 0.), turnover)
        window = max(tm.get("min_window_s") or 0., 2 * turnover)
        first = math.ceil(burn_in / interval)
        if blocks is not None:
            # Retain exact endpoints on both the parent and new sampling clocks.
            common = math.lcm(batch, stride)
            period = common * dt
            start = math.ceil(burn_in / period) * common
            required = max(window, 2 * blocks * turnover, (tm["min_samples"] - 1) * interval,
                           (cfg["num_time_steps"] - start) * dt, 7 * max(blocks, 5) * interval)
            width = math.ceil(required / (period * blocks)) * common
            stage["num_time_steps"] = start + blocks * width
            tm.update(batch_time_steps=stride, burn_in_time_s=start * dt,
                      min_window_s=blocks * width * dt, min_samples=1 + blocks * width // stride)
            stage["monitor"] = None
            return stage
        count = max(math.ceil(window / interval) + 3, tm["min_samples"], 8)
        stage["num_time_steps"] = max(first + count, math.ceil(cfg["num_time_steps"] / stride)) * stride
        tm.update(batch_time_steps=stride, burn_in_time_s=burn_in, min_window_s=window,
                  min_samples=max(tm["min_samples"], 8))
    stage["monitor"] = None
    return stage


def _relative(change, scale):
    if not math.isfinite(change) or not math.isfinite(scale):
        raise ValueError("nonfinite_statistic")
    if scale == 0:
        return None
    answer = abs(change) / scale
    if not math.isfinite(answer):
        raise ValueError("nonfinite_relative_statistic")
    return answer


def _shares(values, exits):
    flows = {z: -values["mass_flow_kg_s:" + z] for z in exits}
    if not flows or not all(is_finite_number(v) and v > 0 for v in flows.values()):
        raise ValueError("invalid_net_outlet_flow")
    if len(flows) == 1:
        return {}
    total = math.fsum(flows.values())
    return {"split:" + z: v/total for z, v in flows.items()}


def _response_keys(conditions):
    feeds, exits = port_zones(conditions)
    keys = {f"drop_pa:{a}:{b}" for a in feeds for b in exits}
    keys.update("mass_flow_kg_s:" + z for z in exits)
    keys.update("mass_flow_kg_s:" + z for z in feeds if conditions[z]["kind"] == "pressure-inlet")
    if len(exits) > 1:
        keys.update("split:" + z for z in exits)
    return keys


def _sample_stats(stage, cfg, conditions, *, include_window=False):
    tm = cfg["transient_monitor"]
    rows = stage["batches"]
    if stage["flow_time_start_s"] != 0:
        raise ValueError("requires_common_zero_time_origin")
    feeds, exits = port_zones(conditions)
    inventories = []
    for row in rows:
        _, balance = port_metrics(conditions, row["fluxes"])
        if not balance["direction_ok"]:
            raise ValueError("reversed_or_closed_port")
        flow = math.fsum(row["fluxes"][z]["mass_flow_kg_s"] for z in feeds)
        inventories.append(row["inventory"]["mass_kg"] / flow)
    turnover = max(inventories)
    active = [r for r in rows if time_reached(r["flow_time_s"], tm["burn_in_time_s"])]
    if len(active) < 8:
        raise ValueError("need_eight_active_samples")
    times = [r["flow_time_s"] for r in active]
    span = times[-1] - times[0]
    keys = set(port_metrics(conditions, active[0]["fluxes"])[0])
    split_drift = {}
    if len(exits) > 1:
        split_window = stats_window(tm, cfg["time_step_s"])
        derived = []
        for row in active:
            shares = _shares(row["metrics"], exits)
            split_window.observe(time_s=row["flow_time_s"], inner_converged=row["all_inner_converged"],
                                 metrics=shares)
            derived.append(dict(row, metrics={**row["metrics"], **shares}))
        active = derived
        split_drift = split_window.evaluate()["metrics"]
        keys.update(split_drift)
    stats, sampling = {}, {}
    # Exclude prescribed inlet flow rates from the fluctuation test.
    responses = _response_keys(conditions)
    for key in sorted(keys):
        item = compute_time_series_stats(active, key)
        stats[key] = dict(mean=item["time_mean"], rms=item["rms_fluctuation"])
        if key in responses:
            sampling[key] = sampling_diagnostics(times, [row["metrics"][key] for row in active],
                                                 turnover_s=turnover, tolerance=tm["mean_rel_tol"])
    result = dict(turnover_s=turnover, observed_start_s=times[0], observed_span_s=span,
                  spinup_turnovers=times[0] / turnover, observed_turnovers=span / turnover,
                  active_samples=len(times), metrics=stats, sampling=sampling, split_drift=split_drift,
                  sufficient_duration=time_reached(times[0], turnover) and time_reached(span, 2 * turnover))
    if include_window:
        result["window_samples"] = [dict(time_s=row["flow_time_s"],
                                         metrics={k:row["metrics"][k] for k in stats}) for row in active]
    return result


def _observe(path, *, allow_refinement_only=False, include_window=False):
    return _observe_loaded(_load(path), allow_refinement_only=allow_refinement_only,
                           include_window=include_window)


def _observe_loaded(loaded, *, allow_refinement_only=False, include_window=False):
    run, store, anchor, receipt, source, job, method = loaded
    spec = anchor["spec"]
    identity = _identity(spec)
    cfg, = spec["solution"]["stages"]
    stage, = receipt["stages"]
    audit = evidence_check(store, spec)
    if (allow_refinement_only and audit.get("reason") == "transient_statistics_unverified"
            and audit["verdict"] == _UNKNOWN and audit["balance"]["overall_verdict"] == _COMPLETE):
        summary, = audit["stages"]
        if summary.get("unconverged_steps"):
            # A rejected active step has no usable statistics. Only suggest a smaller
            # step from the original initial fields, never extend the failed run.
            return identity, None, cfg, dict(
                run_id=run.name, snapshot_sha256=anchor["snapshot_file_sha256"],
                receipt_sha256=source["receipt_sha256"], unconverged_steps=summary["unconverged_steps"])
    rejected = audit.get("reason") == "transient_inner_convergence_failed"
    if audit["verdict"] != _COMPLETE and not (rejected and audit["verdict"] == _UNKNOWN
                                             and audit["balance"]["overall_verdict"] == _COMPLETE):
        raise ValueError("unverified_transient_run:" + str(audit.get("reason", audit["verdict"])))
    summary, = audit["stages"]
    observed = receipt["methods"]["settings_audit"][-1]
    if (observed["phase"] != "final_reload" or observed["observed_setup"]["time"] != "unsteady-2nd-order"
            or any(set(issue) - {"reversed_flow"} for issue in stage["pathology"])
            or (summary["convergence"] != _COMPLETE and not summary.get("unconverged_steps"))):
        raise ValueError("unverified_transient_controls_or_pathology")
    conditions = {spec["bindings"][k]["zone"]: v for k, v in spec["boundaries"].items()}
    rows = stage["batches"]
    last, _ = port_metrics(conditions, rows[-1]["fluxes"])
    reloaded, _ = port_metrics(conditions, receipt["fluxes"])
    if any(not math.isclose(last[k], v, rel_tol=1e-7, abs_tol=1e-10) for k, v in reloaded.items()):
        raise ValueError("terminal_port_readback_mismatch")
    terminal_faces = check_terminal_ports(run, conditions, receipt)
    samples = _sample_stats(stage, cfg, conditions, include_window=include_window)
    backflow = {z: p["incoming_kg_s"] for z, p in audit["ports"].items()
                if conditions[z]["kind"] == "pressure-outlet"}
    steps = [step for row in rows for step in parse_transient_trn(
        run / row["transcript"], max_iter_per_step=cfg["max_iter_per_step"])["steps"]]
    counts = [step["inner_iterations"] for step in steps]
    checks = summary["window"]["metrics"]
    result = dict(run_id=run.name, job_id=job["job_id"], transaction_id=source["tx_id"],
                  approval_method=method, snapshot_sha256=anchor["snapshot_file_sha256"],
                  receipt_sha256=source["receipt_sha256"], time_history_sha256=stage["time_history_sha256"],
                  cas_sha256=receipt["cas_sha256"], dat_sha256=receipt["dat_sha256"],
                  requested_cores=spec["resource_limits"]["max_cores"],
                  time_step_s=cfg["time_step_s"], flow_time_end_s=stage["flow_time_end_s"],
                  samples_s=[row["flow_time_s"] for row in rows],
                  steps=len(steps), iterations=sum(counts), max_inner=max(counts),
                  median_inner=statistics.median(counts), single_iteration_steps=counts.count(1),
                  max_residuals={k: max(s["last_residuals"][k] for s in steps)
                                 for k in spec["solution"]["residual_criteria"]},
                  unconverged_steps=summary.get("unconverged_steps", []), terminal_backflow_kg_s=backflow,
                  reversal_batches=sum("reversed_flow" in issue for issue in stage["pathology"]),
                  terminal_faces=terminal_faces,
                  balance=summary["port_balance"], drift=checks, **samples)
    return identity, observed, cfg, result


def _relative_rms(x, y):
    if any(not is_finite_number(v["rms"]) or v["rms"] < 0 or not is_finite_number(v["mean"]) for v in (x, y)):
        raise ValueError("invalid_fluctuation_statistic")
    if all(v["rms"] <= 32 * math.ulp(v["mean"]) for v in (x, y)):
        return None
    return _relative(y["rms"] - x["rms"], max(x["rms"], y["rms"]))


def _differences(a, b):
    if a.keys() != b.keys():
        raise ValueError("inconsistent_port_metrics")
    deltas = {}
    for key, x in a.items():
        y = b[key]
        scale = max(abs(x["mean"]), abs(y["mean"]))
        deltas[key] = dict(mean=_relative(y["mean"] - x["mean"], scale),
                           rms_over_mean=_relative(y["rms"] - x["rms"], scale),
                           rms_relative=_relative_rms(x, y))
    return deltas


def _compare(levels):
    identity, observed, cfg, base = levels[0]
    tm = cfg["transient_monitor"]
    tolerance = tm["mean_rel_tol"]
    if not is_finite_number(tolerance) or not 0 < tolerance < 1 or tm["mean_abs_tol"] != 0:
        raise ValueError("requires_relative_port_tolerance")
    rows = []
    for i, (fixed, readback, policy, row) in enumerate(levels):
        if fixed != identity or readback != observed:
            raise ValueError("inconsistent_restart_or_controls")
        if (not math.isclose(row["time_step_s"] * 2**i, base["time_step_s"], rel_tol=1e-12)
                or row["steps"] != base["steps"] * 2**i):
            raise ValueError("expected_successive_halving")
        if (len(row["samples_s"]) != len(base["samples_s"]) or row["active_samples"] != base["active_samples"]
                or any(not math.isclose(a, b, rel_tol=1e-10) for a, b in zip(
                    row["samples_s"], base["samples_s"], strict=True))):
            raise ValueError("misaligned_physical_samples")
        rows.append(row.copy())
    conditions = {identity["bindings"][k]["zone"]: v for k, v in identity["boundaries"].items()}
    responses = sorted(_response_keys(conditions))
    if any(sorted(r["sampling"]) != responses or r["metrics"].keys() != base["metrics"].keys()
           or not r["sampling"].keys() <= r["metrics"].keys() for r in rows):
        raise ValueError("inconsistent_fluctuation_responses")
    comparisons = []
    for a, b in combinations(rows, 2):
        delta = _differences(a["metrics"], b["metrics"])
        changes = [entry[k] for entry in delta.values() for k in ("mean", "rms_over_mean")]
        worst = None if None in changes else max(changes)
        unresolved = [k for k in responses if delta[k]["rms_relative"] is None]
        comparisons.append(dict(runs=[a["run_id"], b["run_id"]], differences=delta, max_change=worst,
                                rms_unresolved=unresolved,
                                rms_relative_max=None if unresolved else max(delta[k]["rms_relative"] for k in responses),
                                within_limit=worst is not None and worst <= tolerance))
    reasons = []
    if any(row.get("unconverged_steps") for row in rows):
        reasons.append("unconverged_inner_steps")
    if len(rows) < 3:
        reasons.append("need_three_time_steps")
    if not all(row["sufficient_duration"] for row in rows):
        reasons.append("insufficient_turnovers")
    drifts = [r["drift"] | r["split_drift"] for r in rows]
    if any(not row["metrics"].keys() <= drift.keys() for row, drift in zip(rows, drifts, strict=True)):
        raise ValueError("missing_half_window_statistics")
    if any(v["ok"] is not True for r in rows for v in r["split_drift"].values()):
        reasons.append("split_mean_drift")
    half_rms = [_relative(v["second_half_rms"] - v["first_half_rms"],
                          max(abs(v["first_half_mean"]), abs(v["second_half_mean"])))
                for drift in drifts for v in drift.values()]
    for row, drift in zip(rows, drifts, strict=True):
        row["half_rms_relative"] = {
            k: _relative_rms(*(dict(mean=drift[k][half + "_half_mean"], rms=drift[k][half + "_half_rms"])
                               for half in ("first", "second"))) for k in responses}
    if None in half_rms or max(half_rms) > tolerance:
        reasons.append("fluctuation_drift")
    if not all(pair["within_limit"] for pair in comparisons):
        reasons.append("time_step_sensitivity")
    rms_reasons = reasons.copy()
    if any(type(r.get("requested_cores")) is not int or r["requested_cores"] < 1 for r in rows):
        rms_reasons.append("missing_core_requests")
    elif len({r["requested_cores"] for r in rows}) != 1:
        rms_reasons.append("different_core_requests")
    if any(p["rms_unresolved"] for p in comparisons):
        rms_reasons.append("unresolved_rms_scale")
    if any(d is None for row in rows for d in row["half_rms_relative"].values()):
        rms_reasons.append("unresolved_half_rms_scale")
    if any(d is not None and d > tolerance for row in rows for d in row["half_rms_relative"].values()):
        rms_reasons.append("relative_rms_drift")
    if any(p["differences"][k]["rms_relative"] is not None and p["differences"][k]["rms_relative"] > tolerance
           for p in comparisons for k in responses):
        rms_reasons.append("relative_rms_sensitivity")
    rms_ok = not rms_reasons
    sampling_ok = all(s.get("mean_resolved") is True and s.get("rms_resolved") is True and s.get("blockers") == []
                      for row in rows for s in row["sampling"].values())
    return dict(levels=rows, comparisons=comparisons, relative_tolerance=tolerance,
                source_sha256=identity["source"]["sha256"], data_sha256=identity["source"]["data_sha256"],
                scope="sampled_means_and_rms_normalized_by_mean",
                rms_responses=responses, rms_blockers=rms_reasons, rms_relative_verdict=_COMPLETE if rms_ok else _UNKNOWN,
                long_window_verdict=_COMPLETE if rms_ok and sampling_ok else _UNKNOWN,
                observed=observed, blockers=reasons, verdict=_UNKNOWN if reasons else _COMPLETE)


def _common_window(levels, stride):
    """Plan on the verified coarse clock. No schedule is submitted or frozen."""
    if len(levels) != 3 or type(stride) is not int or stride < 1:
        raise ValueError("common_window_requires_three_levels_and_positive_stride")
    _, _, cfg, base = levels[0]
    dt = cfg["time_step_s"]
    policy = cfg["transient_monitor"]
    batch = cfg.get("batch_time_steps", policy["batch_time_steps"])
    if stride > batch or batch % stride:
        raise ValueError("need_nested_common_sampling")
    for i, (_, _, stage, row) in enumerate(levels):
        parent_stride = stage.get("batch_time_steps",stage["transient_monitor"]["batch_time_steps"])
        if (row["unconverged_steps"] or type(row["requested_cores"]) is not int
                or row["requested_cores"] <= 0 or row["requested_cores"] != base["requested_cores"]
                or parent_stride != batch * 2**i or row["steps"] % parent_stride
                or not math.isclose(dt, stage["time_step_s"] * 2**i, rel_tol=1.e-12)):
            raise ValueError("ineligible_common_time_controls")
    turnover = max(row["turnover_s"] for *_,row in levels)
    burn = max(turnover, policy["burn_in_time_s"])
    start = math.ceil(burn/(dt*batch))*batch
    # Each of five blocks and both half-windows must land on both clocks.
    quantum = 2*batch
    span = max(10*turnover, policy.get("min_window_s") or 0., (base["steps"]-start)*dt,
               (policy["min_samples"]-1)*stride*dt, 35*stride*dt)
    width = math.ceil(span/(5*dt*quantum))*quantum
    end = start + 5*width
    schedules = []
    for i, (_, _, stage, row) in enumerate(levels):
        proposal = deepcopy(stage)
        for k in ("iterations","batch_time_steps"):
            proposal.pop(k, None)
        proposal.update(num_time_steps=end * 2**i, monitor=None)
        proposal["transient_monitor"].update(batch_time_steps=stride * 2**i, burn_in_time_s=start*dt,
                                               min_window_s=5*width*dt, min_samples=1+5*width//stride)
        schedules.append(dict(run_id=row["run_id"], proposed_stage=proposal,
                              max_inner_iterations=proposal["num_time_steps"]*stage["max_iter_per_step"]))
    return dict(scope="clock_proposal_only", source_requested_cores=base["requested_cores"], turnover_s=turnover,
                interval_s=dt*stride, start_s=start*dt, end_s=end*dt, midpoint_s=(start+5*width//2)*dt,
                block_boundaries_s=[(start+i*width)*dt for i in range(6)], levels=schedules)


def time_step_study(runs, *, extend_stride=None, blocks=None, common_stride=None, include_window=False):
    """Compare signed port flow and pressure-drop means and RMS on coincident clocks."""
    if not 1 <= len(runs) <= 3:
        raise ValueError("expected_one_to_three_runs")
    if common_stride is not None and (len(runs) != 3 or extend_stride is not None or blocks is not None):
        raise ValueError("common_stride_requires_only_three_levels")
    if blocks is not None and extend_stride is None:
        raise ValueError("blocks_require_extend_stride")
    levels = [_observe(path, allow_refinement_only=len(runs) == 1, include_window=include_window)
              for path in runs]
    if levels[0][1] is None:
        if extend_stride is not None:
            raise ValueError("refine_before_extending_unconverged_run")
        _, _, cfg, rejected = levels[0]
        return dict(verdict=_UNKNOWN, blockers=["unconverged_inner_steps"], levels=[rejected],
                    proposed_stage=_schedule(cfg, refine=True, turnover=None, stride=None))
    result = _compare(levels)
    if common_stride is not None:
        result["common_window"] = _common_window(levels, common_stride)
    if extend_stride is not None and len(runs) != 1:
        raise ValueError("extend_one_level_at_a_time")
    if len(runs) < 3:
        _, _, cfg, latest = levels[-1]
        if latest["unconverged_steps"] and extend_stride is not None:
            raise ValueError("refine_before_extending_unconverged_run")
        result["proposed_stage"] = _schedule(cfg, refine=extend_stride is None,
                                             turnover=latest["turnover_s"], stride=extend_stride, blocks=blocks)
    return result
