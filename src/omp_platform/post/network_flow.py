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
from .port_fields import check_terminal_ports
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


def _check_wall_samples(audit, *face_counts):
    counts = (*face_counts, audit["total_count"], audit["finite_count"])
    if (any(type(n) is not int or n <= 0 for n in counts) or len(set(counts)) != 1
            or type(audit["non_finite_count"]) is not int or audit["non_finite_count"] != 0):
        raise ValueError("inconsistent_mesh_and_wall_field_coverage")


def _check_wall_coverage(mesh, audit):
    columns = mesh["prism_columns"]
    _check_wall_samples(audit, mesh["wall_faces"], columns["wall_triangles"], columns["traced_columns"])
    if not is_finite_number(columns["coverage"]) or columns["coverage"] != 1.:
        raise ValueError("inconsistent_mesh_and_wall_field_coverage")


def _verify_terminal(check, stage, iterations, imbalance, tolerance):
    """Allow a failed mass check only as a fully replayed iteration-limit diagnostic."""
    ready = check["verdict"] == _COMPLETE
    balance = check["balance"]
    failed = balance["overall_verdict"] == Verdict.FAIL.value
    if not ready and not (check["verdict"] == (Verdict.FAIL.value if failed else _UNKNOWN)
                          and check.get("reason") == "no_monitored_convergence"
                          and stage["stop"] == "iteration_limit" and stage["completed"] == iterations
                          and check["stages"][0]["limiter"] == "iteration_limit"):
        raise ValueError("unverified_steady_solution")
    if failed:
        metric, = balance["matrix"]
        if (ready or metric["metric"] != "mass_balance_rel_err" or metric["verdict"] != Verdict.FAIL.value
                or not is_finite_number(metric["observed"]) or not is_finite_number(metric["tolerance"])
                or metric["tolerance"] != tolerance or not imbalance > tolerance > 0
                or not math.isclose(metric["observed"], imbalance, rel_tol=1.e-10, abs_tol=1.e-14)):
            raise ValueError("inconsistent_failed_mass_check")
    elif balance["overall_verdict"] != _COMPLETE:
        raise ValueError("unverified_mass_check")
    if not check["ports"] or not all(p["matches"] is True for p in check["ports"].values()):
        raise ValueError("unverified_port_integrals")
    return ready


def _observe(level, solved, *, include_series=False, transition=False, bend_grid=None):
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
    if (not cfg.get("monitor") or not stage["batches"] or type(spec["resource_limits"]["max_cores"]) is not int
            or spec["resource_limits"]["max_cores"] < 1):
        raise ValueError("missing_control_evidence")
    conditions = {spec["bindings"][r]["zone"]: bc for r, bc in spec["boundaries"].items()}
    values, imbalance = _responses(conditions, receipt["fluxes"])
    ready = _verify_terminal(check, stage, cfg["iterations"], imbalance, spec["tolerances"]["mass_balance_rel_tol"])
    verify_steady_reload(Convergence.from_spec(spec, 0), stage, receipt["fluxes"],
                         receipt["methods"].get("measurements"))
    last, window = _window(stage, cfg["monitor"], conditions)
    if any(not math.isclose(values[k], v, rel_tol=1e-7, abs_tol=1e-10) for k,v in last.items()):
        raise ValueError("changed_terminal_port_response")
    terminal_faces = check_terminal_ports(run, conditions, receipt)
    height = mesh["first_height_m"] if bend_grid is None else bend_grid["first_height_m"]
    wall, = _wall_measurements(run/"solve/final", spec, 1., {}, height,
                               include_samples=include_series).values()
    stats = wall["audit"]["summary"]
    if not stats or wall["status"] == "blocked":
        raise ValueError("unverified_wall_field")
    if bend_grid is None:
        _check_wall_coverage(mesh, wall["audit"])
    else:
        import h5py
        from .internal_flow import _inspect

        if (mesh["snapshot_sha256"] != anchor["snapshot_file_sha256"] or "bend" not in bend_grid
                or wall["zone"] != "walls" or set(values) != {"drop_pa:feed:discharge","discharge_kg_s:discharge"}):
            raise ValueError("unmatched_bend_solution")
        _check_wall_samples(wall["audit"], bend_grid["faces"]["walls"], mesh["inventory"]["faces"]["walls"]["count"])
        with h5py.File(run/"solve/final/final.cas.h5", "r") as handle:
            _inspect(handle["meshes/1"], bend_grid)
    flags = []
    if not ready or stage["stop"] != "converged":
        flags.append("steady_iteration_limit")
    if not wall["meets_low_re"] or stats["p95"] > 1. or stats["median"] > 1.:
        flags.append("wall_resolution")
    if imbalance > min(.001, spec["tolerances"]["mass_balance_rel_tol"]):
        flags.append("mass_imbalance")
    if stage["pathology"]:
        flags.append("flow_warnings")
    result = dict(run_id=run.name, snapshot_sha256=anchor["snapshot_file_sha256"], job_id=job["job_id"],
                approval_method=method, receipt_sha256=source["receipt_sha256"], mesh_sha256=src["sha256"],
                cas_sha256=receipt["cas_sha256"], dat_sha256=receipt["dat_sha256"],
                requested_cores=spec["resource_limits"]["max_cores"], cells=mesh["cells"], blockers=flags,
                stop=stage["stop"], iterations=stage["completed"], residuals=stage["last"]["values"],
                terminal_faces=terminal_faces,
                last_checks=check["stages"][0]["last_checks"], window=window, terminal=values,
                relative_imbalance=imbalance, y_plus=stats, reversal_warnings=sum(
                    "reversed_flow" in issue for issue in stage["pathology"]),
                outlet_backflow_kg_s={z: check["ports"][z]["incoming_kg_s"] for z in port_zones(conditions)[1]})
    if check["balance"]["overall_verdict"] == Verdict.FAIL.value:
        result["failed_balance_check"] = check["balance"]["matrix"][0]
    if transition:
        from .steady_transition import review_long_windows, review_transition
        result["transition_review"] = review_transition(stage, result, cfg["monitor"])
        result["long_window_review"] = review_long_windows(stage, spec)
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


def network_seed(run, native, solution=None, *, include_series=False, layer_budget=None, transition=False):
    """Inspect one terminal state, including a completed but unconverged initialization."""
    level = _network_level(run, Path(native))
    result = _observe(level, run if solution is None else solution, include_series=include_series,
                      transition=transition)
    report = dict(scope="steady_network_terminal_diagnostic", grid_independence=_UNKNOWN,
                  mesh=level[1], observation=result)
    if layer_budget is not None:
        from ..meshing.feedback import prism_adjustment
        report["layer_advice"] = prism_adjustment(level[1], result, *layer_budget)
    return report


def network_flow_study(runs, native, solutions):
    if not len(runs) == len(native) == len(solutions) == 3:
        raise ValueError("three_grid_and_solution_pairs_required")
    levels = [_network_level(r, Path(n)) for r,n in zip(runs, native, strict=True)]
    preflight = _study(levels)
    rows = [_observe(level, flow) for level,flow in zip(levels, solutions, strict=True)]
    return dict(**_compare(rows, preflight["ratios"]), mesh_preflight=preflight)
