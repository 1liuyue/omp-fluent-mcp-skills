"""Deterministic offline comparison of pinned Run ledgers and terminal evidence."""
from __future__ import annotations

import math
import re
from graphlib import CycleError, TopologicalSorter
from itertools import zip_longest
from pathlib import Path
from typing import Any

from ..security import resolve_confined_path
from ..store import RunStore, RunStoreError

_MISSING = object()


def _changes(a, b, path=""):
    if all(v is _MISSING or isinstance(v, dict) for v in (a, b)):
        left, right = ({} if v is _MISSING else v for v in (a, b))
        if left or right:
            for key in sorted(left.keys() | right.keys()):
                yield from _changes(left.get(key, _MISSING), right.get(key, _MISSING),
                                    f"{path}.{key}" if path else key)
            return
    elif all(v is _MISSING or isinstance(v, list) for v in (a, b)):
        left, right = ([] if v is _MISSING else v for v in (a, b))
        if left or right:
            for index, (x, y) in enumerate(zip_longest(left, right, fillvalue=_MISSING)):
                yield from _changes(x, y, f"{path}[{index}]")
            return
    if type(a) is not type(b) or a != b:
        yield dict(path=path, a=None if a is _MISSING else a, b=None if b is _MISSING else b)


def _read(path, side, verify, reasons):
    from ..project.artifact_view import ArtifactView
    from .solve_evidence import verified_solution

    store = RunStore(path)
    resolve_confined_path(store.run_dir / "input/spec-snapshot.json", [store.run_dir])
    with store.read_snapshot() as view:
        artifacts = ArtifactView(store.run_dir)
        artifacts.store = view  # Reuse this transaction for both views of the Run.
        report = artifacts.inspect(verify_hashes=verify)
        anchor = view.verify_spec_snapshot_integrity()
        spec = anchor.get("spec") or {}
        anchored = bool(anchor["ok"] and spec.get("schema_version") == 4
                        and view.get_kv("spec_snapshot_sha256") and view.get_run_meta(flush_projections=False)["spec_sha256"])
        if not anchored:
            reasons.append(f"{side}:unanchored_spec")
        receipt = {}
        try:
            receipt, _ = verified_solution(view, verify_fields=False)
        except (ValueError, KeyError, IndexError, TypeError, OSError, RunStoreError):
            reasons.append(f"{side}:unverified_terminal_solution")
        if verify and (not report["final_integrity"]["controlled"] or any(
                not item["hash_verified"] for item in report["artifacts"] if not item["pruned"])):
            reasons.append(f"{side}:hash_verification_failed")
        return anchor, spec, receipt, anchored


def _mesh(a, b):
    left, right = a.get("source", {}), b.get("source", {})
    mesh = {k: dict(a=left.get(k), b=right.get(k))
            for k in ("sha256", "cell_count", "dimension", "two_dim_space")}
    mesh["source_sha256"] = mesh.pop("sha256")
    mesh["source_sha256_equal"] = bool(left.get("sha256") and left["sha256"] == right.get("sha256"))
    for key, roles in (("region_roles", lambda s: s.get("topology", {}).get("regions", {})),
                       ("boundary_roles", lambda s: s.get("expanded_boundaries", s.get("boundaries", {})))):
        x, y = roles(a).keys(), roles(b).keys()
        mesh[key] = dict(only_a=sorted(x-y), only_b=sorted(y-x))
    return mesh


def _number(value):
    return value if type(value) in (float, int) and math.isfinite(value) else None


def _time_support(spec, receipt):
    mode = spec["physics"]["flow"]["time_mode"]
    stages = receipt["stages"]
    if mode == "steady" and all(s.get("mode", "steady") == "steady" for s in stages):
        return mode
    if mode != "transient":
        raise ValueError("unknown time support")
    support = []
    for plan, stage in zip(spec["execution"]["stages"], stages, strict=True):
        if stage.get("mode") != "transient":
            if "steps" in plan or support:
                raise ValueError("missing transient stage")
            continue  # Steady initialization.
        # v4 adapter and monitored solves record the same clock under different keys.
        ends = [stage[k] for k in ("flow_time_s", "flow_time_end_s") if k in stage]
        counts = [stage[k] for k in ("steps", "steps_completed") if k in stage]
        dt = _number(plan["time_step_s"])
        if not ends or not counts or dt is None or dt <= 0:
            raise ValueError("incomplete transient clock")
        end, steps = ends[0], plan["steps"]
        if (("time_step_s" in stage and _number(stage["time_step_s"]) != dt)
                or any(_number(t) is None or t != end for t in ends)
                or any(type(n) is not int or n <= 0 or n != steps for n in counts)):
            raise ValueError("inconsistent transient clock")
        start = None
        if "flow_time_start_s" in stage:
            start = _number(stage["flow_time_start_s"])
            if start is None or not math.isclose(end - start, steps * dt, rel_tol=1e-7):
                raise ValueError("inconsistent transient clock")
        monitor = plan.get("transient_monitor", {})
        window = tuple(monitor.get(k) for k in ("burn_in_time_s", "min_window_s", "min_samples", "batch_time_steps"))
        stats = stage.get("stats_window")
        span = samples = None
        if stats is not None:
            if not isinstance(stats, dict):
                raise ValueError("invalid transient statistics")
            span, samples = _number(stats.get("window_span_s")), stats.get("active_samples")
            if span is None or span <= 0 or type(samples) is not int or samples <= 0:
                raise ValueError("incomplete transient statistics")
        support.append((steps, dt, start, end, window, span, samples))
    if not support:
        raise ValueError("missing transient support")
    return support


def _target_binding(spec, target):
    """Resolve only the selected roles. Boundary values are study parameters."""
    if not target or "role" not in target:
        return None  # Coordinates and other geometric selectors live in the node itself.
    top = spec["topology"]
    kind, role = target["kind"], target["role"]

    def region(name):
        item = top["regions"][name]
        return name, item["kind"], item["zone"]

    def boundary(name, item):
        owner = item.get("region")
        # Generated defaults encode a mesh name, not an explicit cross-mesh role.
        mesh = spec["source"]["sha256"] if name.startswith("@default:") else None
        return name, item["kind"], item["zone"], region(owner) if owner else None, mesh

    if kind == "region":
        return region(role)
    if kind == "interface":
        item = top["interfaces"][role]
        return (item["kind"], item["zones"], item["conformal"], tuple(map(region, item["regions"])))
    boundaries = spec["expanded_boundaries"]
    if kind == "boundary":
        return boundary(role, boundaries[role])
    resolved = spec["resolved_entity_groups"][role]["resolved_zones"]
    zones = set(resolved)
    if not zones or len(zones) != len(resolved):
        raise ValueError("invalid group")
    members = {item["zone"]: boundary(name, item) for name, item in boundaries.items() if item["zone"] in zones}
    for name, item in top["interfaces"].items():
        for zone in item["zones"]:
            if zone in zones:
                members[zone] = (name, item["kind"], tuple(map(region, item["regions"])))
    if members.keys() != zones:
        raise ValueError("unresolved face group")
    return members


def _expression_bindings(spec, expression):
    named = spec.get("named_expressions", {})
    used = {}
    pending = [expression]
    while pending:
        for name in re.findall(r"\b[A-Za-z][A-Za-z0-9_]*\b", pending.pop()):
            if name in named and name not in used:
                used[name] = named[name]
                pending.append(named[name]["expression"])
    return used


def _definition(spec, raw, context):
    from ..ir import ObservationSpec

    # Compare the complete typed node (including expression units, phase-qualified
    # fields, reference target and direction), except for convergence tolerances.
    obs = ObservationSpec.model_validate(raw)
    if obs.per_zone or obs.temporal:
        raise ValueError("expected structured observation")
    node = obs.model_dump(exclude_none=True, exclude={"monitor_tol"})
    node["depends_on"] = sorted(obs.depends_on)
    bindings = [_target_binding(spec, node.get(k)) for k in ("target", "reference_target")]
    source, physics = spec["source"], spec["physics"]
    depth = pressure = coefficient = None
    if source.get("two_dim_space") == "planar" and obs.reduction in (
            "integral", "flux", "force-coefficient", "moment-coefficient"):
        depth = tuple(source[k] for k in ("planar_depth_m", "reference_depth_m", "integral_scale"))
        if any(_number(v) is None or v <= 0 for v in depth):
            raise ValueError("invalid planar depth")
    if obs.reduction.endswith("-coefficient"):
        refs = spec["reference_values"]
        coefficient = (refs["area_m2"], refs["velocity_m_s"], refs["density_kg_m3"],
                       refs["length_m"] if obs.reduction == "moment-coefficient" else None)
    field = node["field"]
    expressions = {}
    factor = 1.
    if "expression" in field:
        if "unit" not in field:
            raise ValueError("missing expression unit")
        if obs.target.kind != "derived":
            expressions = _expression_bindings(spec, field["expression"])
            # These reductions preserve the explicitly declared field unit.
            # An integral or a derived formula can change its dimension.
            if obs.reduction in ("area-average", "mass-average", "volume-average", "min", "max", "quantile"):
                if field["unit"] == "kPa":
                    field["unit"], factor = "Pa", 1000.
    if (coefficient or "pressure" in field.get("name", "") or field.get("name", "").split("/")[-1] == "SV_P"
            or ("expression" in field and obs.target.kind != "derived")):
        pressure = (physics["flow"]["operating_pressure_pa"], spec.get("reference_values", {}).get("pressure_pa"))
    return dict(node=node, bindings=bindings, depth=depth, pressure=pressure, coefficient=coefficient,
                context=context, expressions=expressions), factor


def _definitions(spec, receipt):
    """Missing or unusable evidence only removes permission to subtract."""
    definitions = {}
    try:
        source = spec["source"]
        dim = source["dimension"]
        space = source.get("two_dim_space")
        if (dim, space) not in ((3, None), (2, "planar"), (2, "axisymmetric")):
            return definitions
        mp = spec["physics"]["multiphase"]
        context = (dim, space, mp["model"], mp["phases"], _time_support(spec, receipt))
        observations = spec["observations"]
    except (KeyError, TypeError, ValueError, AttributeError):
        return definitions
    for name, value in receipt.get("observations", {}).items():
        if _number(value) is None:
            continue
        try:
            definition, factor = _definition(spec, observations[name], context)
            # Only v4 conservation receipts bind observation readback to the
            # frozen names and scalar values in verified_solution.
            if "expression" in definition["node"]["field"] and "conservation" not in receipt:
                continue
            definitions[name] = definition, factor
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return definitions


def _matching_observations(left, right):
    # Propagate incompatibility through the DAG. Missing dependencies and
    # cycles in historical data cannot establish a comparable scalar.
    pending, factors = {}, {}
    for name in left.keys() & right.keys():
        definition, a = left[name]
        other, b = right[name]
        if definition == other:
            pending[name] = definition["node"]["depends_on"]
            factors[name] = b / a
    graph = TopologicalSorter(pending)
    try:
        graph.prepare()
    except CycleError:
        pass  # get_ready still exposes the independent acyclic portion.
    matched = {}
    while graph.is_active():
        ready = [name for name in graph.get_ready() if name in pending]
        if not ready:
            break
        matched.update((name, factors[name]) for name in ready)
        # Derived formulas operate on raw upstream numbers. Unit conversions
        # are local to a row and cannot be carried through an arbitrary formula.
        graph.done(*(name for name in ready if factors[name] == 1.))
    return matched


def _deltas(left, right, matched=None):
    result = {}
    for name in sorted(left.keys() | right.keys()):
        a, b = _number(left.get(name)), _number(right.get(name))
        factor = 1 if matched is None else matched.get(name)
        delta = None
        if factor is not None and a is not None and b is not None:
            delta = _number((b if factor == 1 else b * factor) - a)
        result[name] = dict(a=a, b=b, delta=delta,
                            rel_delta=_number(delta / abs(a)) if a and delta is not None else None)
    return result


def _terminal(receipt):
    stage = receipt.get("stages", [{}])[-1]
    last = stage.get("last") or {}
    if not last and stage.get("batches"):
        batch = stage["batches"][-1]
        last = batch.get("last") or batch.get("last_residuals") or {}
    return last.get("values", last) if isinstance(last, dict) else {}


def _metrics(a, b, matched):
    left, right = (r.get("conservation", {}).get("checks", {}) for r in (a, b))
    conservation = {}
    for key in sorted(left.keys() | right.keys()):
        x, y = left.get(key, {}), right.get(key, {})
        conservation[key] = dict(a_verdict=x.get("verdict"), b_verdict=y.get("verdict"),
                                 a_error=_number(x.get("absolute_error")), b_error=_number(y.get("absolute_error")))
    return dict(observations=_deltas(a.get("observations", {}), b.get("observations", {}), matched),
                conservation=conservation, terminal_residuals=_deltas(_terminal(a), _terminal(b)))


def compare_runs(run_a: str | Path, run_b: str | Path, *, verify_hashes: bool = False) -> dict[str, Any]:
    """Keep raw values, express changes in A's units and use |A| for nonzero baselines."""
    reasons = []
    x, a, first, anchored_a = _read(run_a, "a", verify_hashes, reasons)
    y, b, second, anchored_b = _read(run_b, "b", verify_hashes, reasons)
    physical, binding = (bool(x.get(k) and x[k] == y.get(k)) for k in ("physical_sha256", "binding_sha256"))
    changes = sorted(_changes(a, b), key=lambda row: row["path"])
    sections = sorted({row["path"].split(".", 1)[0].split("[", 1)[0] for row in changes})
    spec = dict(both_anchored=anchored_a and anchored_b, physical_sha256_equal=physical,
                binding_sha256_equal=binding, changed_sections=sections, changes=changes)
    mesh = _mesh(a, b)
    if reasons:
        basis = "unverified_or_incomplete"
    elif physical and not binding and not (set(sections) & {"observations", "acceptance"}):
        basis = "same_physics_mesh_study"
    elif mesh["source_sha256_equal"] and binding:
        basis = "same_mesh_parameter_study"
    else:
        basis = "general_comparison"
    matched = {} if reasons else _matching_observations(_definitions(a, first), _definitions(b, second))
    return dict(spec_diff=spec, mesh_diff=mesh, metrics_diff=_metrics(first, second, matched),
                comparability=dict(comparable=not reasons, basis=basis, reasons=reasons, changed_sections=sections))
