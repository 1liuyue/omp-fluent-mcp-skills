"""Comparable study inputs, bounded designs and numerical validation."""
from itertools import product
from math import prod, sqrt
from statistics import fmean, stdev

from ..gci_sensitivity import compute_gci
from .health import integer, number, positive
from .planning import digest


def compare_runs(*, runs, metric, unit):
    if not isinstance(runs, list) or not 2 <= len(runs) <= 256 or not unit or not metric:
        raise ValueError("supply 2..256 runs with a named metric and unit")
    rows = []
    seen = set()
    for run in runs:
        name = run["id"]
        if not name or name in seen:
            raise ValueError("unique run ids required")
        seen.add(name)
        result = run["metrics"][metric]
        value = result["value"]
        if result["unit"] != unit or not number(value):
            raise ValueError("inconsistent units or invalid observation")
        base = rows[0]["value"] if rows else value
        rows.append(dict(id=name, value=value, delta=value-base,
                         relative_delta=(value-base)/abs(base) if base else None))
    return dict(status="ok", metric=metric, unit=unit, rows=rows)


def grid_study(*, runs, metric, unit, dim, tolerance_pct=2.0):
    if len(runs) != 3 or dim not in (2, 3):
        raise ValueError("declare three comparable grids and dimension 2 or 3")
    positive(tolerance_pct, "tolerance_pct")
    grids = sorted(runs, key=lambda r: integer(r["cells"], "cells"), reverse=True)
    if len({r["cells"] for r in grids}) < 3:
        raise ValueError("cell counts must differ")
    if (not grids[0].get("fixed_setup") or len({digest(r["fixed_setup"]) for r in grids}) != 1
            or any(r.get("converged") is not True for r in grids)):
        raise ValueError("require matched physics and converged grids")
    table = compare_runs(runs=grids, metric=metric, unit=unit)
    a, b, c = [row["value"] for row in table["rows"]]
    if not a or (c-b)*(b-a) <= 0:
        return {**table, "applicability": "UNRESOLVED", "gci": None,
                "reason": "oscillatory, degenerate or zero-reference sequence"}
    result = compute_gci(n_fine=grids[0]["cells"], n_medium=grids[1]["cells"],
                         n_coarse=grids[2]["cells"], phi_fine=a, phi_medium=b,
                         phi_coarse=c, dim=dim, max_gci_fine_pct=tolerance_pct)
    return {**table, "gci": result, "applicability": "REVIEW" if result.get("warnings")
            or result.get("status") != "EVIDENCE-COMPLETE" else "MONOTONIC"}


def recommend_mesh_refinement(*, cells, dim, refinement=1.5, max_cells=None, negative_cells=0):
    integer(cells, "cells")
    integer(negative_cells, "negative_cells", 0)
    if dim not in (2, 3) or not number(refinement) or not 1 < refinement <= 4:
        raise ValueError("use dimension 2/3 and refinement in (1,4]")
    targets = [round(cells * refinement**(dim*i)) for i in range(3)]
    blocked = (negative_cells > 0 or len(set(targets)) != 3
               or (max_cells is not None and targets[-1] > integer(max_cells, "max_cells")))
    return dict(status="ok", dry_run=True, blocked=blocked, target_cells=targets,
                review=["topology", "wall treatment and y+", "local gradients", "monitor stability"])


def parameter_study(*, parameters, completed=None, max_runs=32):
    """Enumerate deterministic pending work. Never execute solver writes."""
    integer(max_runs, "max_runs")
    if not parameters or len(parameters) > 16 or max_runs > 256:
        raise ValueError("limit design to 16 parameters and 256 runs")
    keys = sorted(parameters)
    for values in parameters.values():
        if not isinstance(values, list) or not values or not all(number(v) for v in values):
            raise ValueError("expected finite numeric arrays")
        if len(set(values)) != len(values):
            raise ValueError("duplicate level")
    if prod(map(len, parameters.values())) > max_runs:
        raise ValueError("study exceeds max_runs")
    done = set(completed or [])
    jobs = []
    for point in product(*(parameters[key] for key in keys)):
        setting = dict(zip(keys, point))
        uid = digest(setting)
        if uid not in done:
            jobs.append({"point_id": uid, "settings": setting})
    return dict(status="ok", dry_run=True, pending=jobs)


def estimate_uncertainty(*, values, unit, independent_standard_components, coverage_factor=2):
    if len(values) < 2 or not all(number(v) for v in values) or not unit:
        raise ValueError("supply at least two finite repeats in the same unit")
    if any(not number(v) or v < 0 for v in independent_standard_components):
        raise ValueError("invalid independent standard uncertainty")
    u_a = stdev(values) / sqrt(len(values))
    combined = sqrt(u_a**2 + sum(v**2 for v in independent_standard_components))
    return dict(status="ok", mean=fmean(values), unit=unit, u_a=u_a, combined=combined,
                expanded=combined*positive(coverage_factor, "coverage_factor"), k=coverage_factor,
                assumption="independent components in stated unit, coverage probability unspecified")


def query_simulation_history(*, records, query, limit=10):
    integer(limit, "limit")
    if limit > 50 or len(records) > 1000 or not query.strip():
        raise ValueError("provide query, <=1000 records and limit <=50")
    hits = []
    for record in records:
        selected = {k: str(record.get(k, ""))[:512] for k in ("id","mode","status","summary")}
        if query.casefold() in " ".join(selected.values()).casefold():
            hits.append(selected)
    return dict(status="ok", matches=hits[:limit], total=len(hits))
