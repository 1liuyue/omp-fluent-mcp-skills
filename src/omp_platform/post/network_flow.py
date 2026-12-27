"""Post-solve grid sensitivity of three explicitly matched steady SST networks."""
from __future__ import annotations

import math
from pathlib import Path

from ..convergence.transient_metrics import port_metrics, port_zones
from ..jobs.convergence import Convergence
from ..meshing.feedback import _wall_measurements
from ..physics.scales import compute_gci, evaluate_gci_iteration_pairs
from ..tx.case_spec_ir import is_finite_number
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .internal_flow import _load
from .network_grid import _network_level, _study
from .solve_evidence import evidence_check, verify_steady_reload

_COMPLETE = MECHANICAL_MAX_VERDICT.value
_UNKNOWN = Verdict.UNKNOWN.value


def _responses(conditions, fluxes):
    ports, balance = port_metrics(conditions, fluxes)
    if not balance["direction_ok"]:
        raise ValueError("wrong_port_direction")
    _, exits = port_zones(conditions)
    values = {k: v for k, v in ports.items() if k.startswith("drop_pa:")}
    flows = {k: -ports["mass_flow_kg_s:" + k] for k in exits}
    total = math.fsum(flows.values())
    for key, value in flows.items():
        values["discharge_kg_s:" + key] = value
        if len(flows) > 1:
            values["split:" + key] = value / total
    return values, balance["relative_imbalance"]


def _window(stage, policy, conditions):
    end = stage["last"]["iter"]
    rows = []
    for row in reversed(stage["batches"]):
        rows.append(row)
        if (row.get("window_reset") or (len(rows) >= policy["window"]
                and end - row["last"]["iter"] >= policy["min_span_iterations"])):
            break
    span = end - rows[-1]["last"]["iter"]
    if len(rows) < max(2, policy["window"]) or span < policy["min_span_iterations"]:
        raise ValueError("incomplete_terminal_iteration_window")
    samples = [_responses(conditions, row["fluxes"])[0] for row in rows]
    extents = {}
    for name in samples[0]:
        values = [s[name] for s in samples]
        extents[name] = max(values)-min(values)
    return samples[0], dict(iterations=span, samples=len(rows), ranges=extents)


def _observe(level, solved, *, include_series=False):
    (settings, _), mesh = level
    run, store, anchor, receipt, source, job, method = _load(solved)
    spec = anchor["spec"]
    src = spec["source"]
    if (src["kind"] != "mesh" or src["dimension"] != 3 or src["coord_unit"] != "m"
            or src.get("scale_factor") not in (1, None) or src["cell_count"] != mesh["cells"]
            or src["sha256"] != mesh["mesh_sha256"] or spec["physics"]["time_mode"] != "steady"
            or spec["regime"]["compressible"] or spec["physics"]["energy"]
            or settings != {k:v for k,v in spec.items() if k not in ("resource_limits", "source", "figures")}):
        raise ValueError("mismatched_network_or_settings")
    cfg, = spec["solution"]["stages"]
    stage, = receipt["stages"]
    check = evidence_check(store, spec)
    ready = check["verdict"] == _COMPLETE
    if (not cfg.get("monitor") or not stage["batches"] or type(spec["resource_limits"]["max_cores"]) is not int
            or spec["resource_limits"]["max_cores"] < 1):
        raise ValueError("missing_control_evidence")
    if not ready and not (check["verdict"] == _UNKNOWN and check.get("reason") == "no_monitored_convergence"
                          and stage["stop"] == "iteration_limit" and stage["completed"] == cfg["iterations"]):
        raise ValueError("unverified_steady_solution")
    if (check["balance"]["overall_verdict"] != _COMPLETE or not check["ports"]
            or not all(p["matches"] is True for p in check["ports"].values())):
        raise ValueError("unverified_port_integrals")
    verify_steady_reload(Convergence.from_spec(spec, 0), stage, receipt["fluxes"],
                         receipt["methods"].get("measurements"))
    conditions = {spec["bindings"][r]["zone"]: bc for r, bc in spec["boundaries"].items()}
    values, imbalance = _responses(conditions, receipt["fluxes"])
    last, window = _window(stage, cfg["monitor"], conditions)
    if any(not math.isclose(values[k], v, rel_tol=1e-7, abs_tol=1e-10) for k,v in last.items()):
        raise ValueError("changed_terminal_port_response")
    wall, = _wall_measurements(run/"solve/final", spec, 1., {}, mesh["first_height_m"],
                               include_samples=include_series).values()
    stats = wall["audit"]["summary"]
    if not stats or wall["status"] == "blocked":
        raise ValueError("unverified_wall_field")
    flags = []
    if not ready or stage["stop"] != "converged":
        flags.append("steady_iteration_limit")
    if not wall["meets_low_re"] or stats["p95"] > 1. or stats["median"] > 1.:
        flags.append("wall_resolution")
    if imbalance > min(.001, spec["tolerances"]["mass_balance_rel_tol"]):
        flags.append("mass_imbalance")
    if stage["pathology"]:
        flags.append("flow_warnings")
    if mesh["prism_columns"]["coverage"] != 1.:
        flags.append("incomplete_layer_coverage")
    result = dict(run_id=run.name, snapshot_sha256=anchor["snapshot_file_sha256"], job_id=job["job_id"],
                approval_method=method, receipt_sha256=source["receipt_sha256"], mesh_sha256=src["sha256"],
                cas_sha256=receipt["cas_sha256"], dat_sha256=receipt["dat_sha256"],
                requested_cores=spec["resource_limits"]["max_cores"], cells=mesh["cells"], blockers=flags,
                stop=stage["stop"], iterations=stage["completed"], residuals=stage["last"]["values"],
                last_checks=check["stages"][0]["last_checks"], window=window, terminal=values,
                relative_imbalance=imbalance, y_plus=stats, reversal_warnings=sum(
                    "reversed_flow" in issue for issue in stage["pathology"]),
                outlet_backflow_kg_s={z: check["ports"][z]["incoming_kg_s"] for z in port_zones(conditions)[1]})
    if include_series:
        monitor = cfg["monitor"]
        result["series"] = dict(step_sha256=level[0][1]["step_sha256"], wall_zone=wall["zone"],
                                face_count=wall["audit"]["total_count"], y_plus=wall["samples"],
                                continuity_limit=monitor["residual_limits"]["continuity"],
                                batch_iterations=monitor["batch_iterations"],
                                continuity=[[b["last"]["iter"], b["last"]["values"]["continuity"]]
                                            for b in stage["batches"]])
    return result


def _compare(rows, ratios):
    if (len(rows) != 3 or len(ratios) != 2 or not all(is_finite_number(r) and r >= 1.3 for r in ratios)
            or not rows[0]["terminal"] or any(row["terminal"].keys() != rows[0]["terminal"].keys()
            or row["window"]["ranges"].keys() != row["terminal"].keys() for row in rows)):
        raise ValueError("three_consistent_network_levels_required")
    flags = {k for row in rows for k in row["blockers"]}
    if len({r["requested_cores"] for r in rows}) != 1:
        flags.add("different_core_requests")
    results = {}
    for key in rows[0]["terminal"]:
        values = [r["terminal"][key] for r in rows]
        spans = [r["window"]["ranges"][key] for r in rows]
        if not all(is_finite_number(v) for v in values+spans) or min(spans) < 0:
            raise ValueError("invalid_network_quantity")
        change = abs(values[1]/values[2]-1.) if values[2] else None
        if change is not None and not math.isfinite(change):
            raise ValueError("nonfinite_grid_change")
        pairs = evaluate_gci_iteration_pairs(values, spans, .25)
        issues = sorted(flags)
        if any(not is_finite_number(p[k]) for p in pairs for k in ("allowed", "scatter")):
            raise ValueError("nonfinite_iteration_scatter")
        if not all(p["resolved"] for p in pairs):
            issues.append("iteration_scatter")
        if change is None:
            issues.append("zero_fine_scale")
        grid = None
        verdict = _UNKNOWN
        if not issues:
            grid = compute_gci(*values, ratios[1], ratios[0])
            asymptote = grid.get("asymptotic_ratio")
            if grid["mode"] != "gci_valid":
                issues.append(grid["reason"])
            elif not is_finite_number(asymptote) or not .95 <= asymptote <= 1.05:
                issues.append("outside_asymptotic_band")
            elif change > .02 or max(grid["gci_medium_pct"], grid["gci_fine_pct"]) > 2.:
                verdict = Verdict.FAIL.value
                issues.append("grid_tolerance_exceeded")
            else:
                verdict = _COMPLETE
        results[key] = dict(terminal_values=values, medium_fine_change=change, iteration_pairs=pairs,
                            gci=grid, blockers=issues, verdict=verdict)
    states = {item["verdict"] for item in results.values()}
    status = (Verdict.FAIL.value if Verdict.FAIL.value in states else
              _COMPLETE if states == {_COMPLETE} else _UNKNOWN)
    return dict(scope="steady_network_terminal_sensitivity", levels=rows, refinement_ratios=ratios,
                quantities=results, grid_independence=status, relative_limit=.02,
                asymptotic_band=[.95, 1.05], max_iteration_fraction=.25)


def network_seed(run, native, solution=None, *, include_series=False):
    """Inspect one terminal state, including a completed but unconverged initialization."""
    level = _network_level(run, Path(native))
    result = _observe(level, run if solution is None else solution, include_series=include_series)
    return dict(scope="steady_network_terminal_diagnostic", grid_independence=_UNKNOWN,
                mesh=level[1], observation=result)


def network_flow_study(runs, native, solutions):
    if not len(runs) == len(native) == len(solutions) == 3:
        raise ValueError("three_grid_and_solution_pairs_required")
    levels = [_network_level(r, Path(n)) for r,n in zip(runs, native, strict=True)]
    preflight = _study(levels)
    rows = [_observe(level, flow) for level,flow in zip(levels, solutions, strict=True)]
    return dict(**_compare(rows, preflight["ratios"]), mesh_preflight=preflight)
