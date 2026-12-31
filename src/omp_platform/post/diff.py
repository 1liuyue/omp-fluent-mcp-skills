"""Deterministic offline comparison of pinned Run ledgers and terminal evidence."""
from __future__ import annotations

import math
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


def _deltas(left, right):
    result = {}
    for name in sorted(left.keys() | right.keys()):
        a, b = _number(left.get(name)), _number(right.get(name))
        delta = _number(b-a) if a is not None and b is not None else None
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


def _metrics(a, b):
    left, right = (r.get("conservation", {}).get("checks", {}) for r in (a, b))
    conservation = {}
    for key in sorted(left.keys() | right.keys()):
        x, y = left.get(key, {}), right.get(key, {})
        conservation[key] = dict(a_verdict=x.get("verdict"), b_verdict=y.get("verdict"),
                                 a_error=_number(x.get("absolute_error")), b_error=_number(y.get("absolute_error")))
    return dict(observations=_deltas(a.get("observations", {}), b.get("observations", {})),
                conservation=conservation, terminal_residuals=_deltas(_terminal(a), _terminal(b)))


def compare_runs(run_a: str | Path, run_b: str | Path, *, verify_hashes: bool = False) -> dict[str, Any]:
    """Compare B against A. Relative changes use |A| and are undefined for a zero baseline."""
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
    return dict(spec_diff=spec, mesh_diff=mesh, metrics_diff=_metrics(first, second),
                comparability=dict(comparable=not reasons, basis=basis, reasons=reasons, changed_sections=sections))
