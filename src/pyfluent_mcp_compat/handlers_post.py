"""Extracted L4 (post-processing/audit) tool handlers for OmpMcpServer."""
from __future__ import annotations

from itertools import chain
from typing import TYPE_CHECKING, Any

from omp_platform.physics import audit_field_physicality, audit_yplus, compare_field_coverage, compute_gci
from omp_platform.post import finite_stats, sample_vector_rows
from omp_platform.post.solve_evidence import audit_run_flux
from omp_platform.store import RunStore
from omp_platform.tx import reconcile_post_solve
from omp_platform.verdicts import Verdict

if TYPE_CHECKING:
    from .server import OmpMcpServer

POST_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "field_extract",
        "flux_audit",
        "validation_audit",
    }
)


def handle_post_tool(
    server: OmpMcpServer,
    name: str,
    args: dict[str, Any],
    store: RunStore | None,
) -> dict[str, Any]:
    """Dispatch L4 post-processing and numerical audit tools."""
    if name == "field_extract":
        if "values" not in args:
            return _extract(server, args, store)
        vals = args["values"]
        components = chain.from_iterable(vals) if vals and isinstance(vals[0], list) else vals
        return {
            "status": "ok",
            "sample": sample_vector_rows(vals, limit=args.get("sample_limit", 5)),
            "stats": finite_stats(components),
        }

    if name == "flux_audit":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        integrity = store.verify_spec_snapshot_integrity()
        if error := server._snapshot_error(store, integrity):
            if not integrity["ok"]:
                error["spec_integrity"] = {k: v for k, v in integrity.items() if k != "spec"}
            return error
        spec_obj = integrity.get("spec")
        if not isinstance(spec_obj, dict):
            return {"status": "ok", "overall_verdict": Verdict.UNKNOWN.value, "reason": "missing_spec_snapshot"}
        if spec_obj.get("schema_version") == 4:
            return _graph_audit(store, args.get("observed_metrics"))
        return {
            "status": "ok",
            "source": "caller_supplied",
            "exploratory": True,
            **reconcile_post_solve(spec_obj, args.get("observed_metrics", {})),
        }

    if name == "validation_audit":
        mode = str(args["mode"]).strip().lower()
        if mode == "physicality":
            return physicality(args)
        if mode == "yplus":
            return {
                "status": "ok",
                **audit_yplus(
                    args["yplus_values"],
                    wall_treatment=str(args.get("wall_treatment", "low_re")),
                ),
            }
        if mode == "gci":
            return {
                "status": "ok",
                **compute_gci(
                    phi_coarse=args["phi_coarse"],
                    phi_medium=args["phi_medium"],
                    phi_fine=args["phi_fine"],
                    r21=args["r21"],
                    r32=args["r32"],
                ),
            }
        if mode == "field_coverage":
            return {
                "status": "ok",
                **compare_field_coverage(
                    args["planned_ids"],
                    args["observed_records"],
                ),
            }
        return {"status": "error", "error_code": "invalid_mode", "message": f"Unsupported mode: {mode}"}

    return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled post tool: {name}"}


def physicality(args):
    try:
        result = audit_field_physicality(**{k: v for k, v in args.items() if k != "mode"})
    except ValueError:
        return dict(status="error", error_code="invalid_arguments")
    return dict(status="ok", mode="physicality", **result)


def _extract(server, args, store):
    from omp_platform.ir import ObservationSpec, ReferenceValuesSpec
    from omp_platform.post.postop import PostOp, cross_check_observations
    from omp_platform.post.solve_evidence import verified_solution
    from omp_platform.security import resolve_confined_path
    from omp_platform.store import FINAL_SOLUTION_FILES
    from .fluent242.adapter import frozen_graph, verify_graph_inputs

    def confined(path):
        if not server.allowed_roots:
            raise ValueError("allowed_roots_required")
        return resolve_confined_path(path, server.allowed_roots, must_exist=True)

    options = dict(chunk_size=args.get("chunk_size", 16384), sample_limit=args.get("sample_limit", 5))
    names = args.get("observation_names")
    if "run_dir" in args:
        if store is None:
            return dict(status="error", error_code="run_not_found")
        root = confined(args["run_dir"])
        with store.read_snapshot() as view:
            spec = frozen_graph(view)["spec"]
            verify_graph_inputs(view, spec)
            receipt, source = verified_solution(view, verify_fields=True)
            cas, dat = (confined(root / FINAL_SOLUTION_FILES[k]) for k in ("final_case", "final_data"))
            online = receipt["observations"]
            series = {k: v["samples"] for k, v in online.items() if isinstance(v, dict) and "samples" in v}
            engine = PostOp(cas, dat, spec=spec, contacts=receipt.get("contacts"), **options)
            results = engine.execute(observation_names=names, series=series)
            if series:
                source["temporal_samples"] = "reload_receipt"
            out = dict(status="ok", observations=results, source=source, simulated=receipt["simulated"])
            if args.get("cross_check"):
                out["cross_check"] = cross_check_observations(
                    results, {k: online[k] for k in results if k in online},
                    tolerances=spec["acceptance"]["observation_tolerances"])
            return out

    cas, dat = confined(args["cas_path"]), confined(args["dat_path"])
    try:
        nodes = {k: ObservationSpec.model_validate(v) for k, v in args["observations"].items()}
        refs = ReferenceValuesSpec.model_validate(args.get("reference_values", {}))
    except ValueError:
        return dict(status="error", error_code="invalid_arguments")
    spec = dict(reference_values=refs.model_dump(exclude_none=True),
                source=dict(planar_depth_m=args.get("planar_depth_m", 1.)))
    results = PostOp(cas, dat, spec=spec, **options).execute(nodes, observation_names=names)
    return dict(status="ok", observations=results, source="explicit_cff")


def _graph_audit(store, metrics):
    """Flat MCP keys use e.g. mass.fluxes.inlet and interface-heat-balance.joint.a."""
    from hashlib import sha256
    import json

    from omp_platform.post.conservation import audit_v4_conservation
    from omp_platform.security import resolve_confined_path
    from omp_platform.store import sha256_file
    from omp_platform.store._publication import solution_origin, verified_group
    from omp_platform.tx.binding import verify_recorded_preview
    from .fluent242.adapter import frozen_graph, verify_graph_inputs

    graph = frozen_graph(store)
    balances = {}
    if metrics:
        for path, value in metrics.items():
            *parts, key = path.split(".")
            node = balances
            for part in parts:
                node = node.setdefault(part, {})
                if not isinstance(node, dict):
                    raise ValueError("conflicting_observation_keys")
            if key in node:
                raise ValueError("conflicting_observation_keys")
            node[key] = value
        return dict(status="ok", source="caller_supplied", exploratory=True,
                    **audit_v4_conservation(graph, balances))
    try:
        verify_graph_inputs(store, graph["spec"])
        from omp_platform.post.solve_evidence import verified_solution
        receipt, source = verified_solution(store, verify_fields=True)
        if 'conservation' not in receipt:
            return dict(status="ok", **audit_run_flux(store, graph["spec"]))
        tx, = [row for row in store.list_transactions() if row["outcome"] == "committed"
               and json.loads(row["request_json"])["patch"].get("solve_spec")]
        group = verified_group(store, "solution", tx_id=tx["tx_id"])
        if not group or not verify_recorded_preview(store, tx, json.loads(tx["request_json"]),
                                                     store.verify_spec_snapshot_integrity()):
            raise ValueError("unverified_publication")
        files, hashes = {}, {}
        for row in group["files"]:
            path = resolve_confined_path(row["rel_path"], [store.run_dir], must_exist=True)
            if sha256_file(path) != row["sha256"]:
                raise ValueError("solution_changed")
            files[row["role"]] = path
            hashes[row["role"]] = row["sha256"]
        raw = files["reload_receipt"].read_bytes()
        if sha256(raw).hexdigest() != hashes["reload_receipt"]:
            raise ValueError("solution_changed")
        receipt = json.loads(raw)
        if (receipt["publication_origin"] != solution_origin(store, tx["tx_id"])
                or receipt["cas_sha256"] != hashes["final_case"] or receipt["dat_sha256"] != hashes["final_data"]
                or receipt["mutation_tier"] != graph["mutation_tier"]
                or receipt["source_sha256"] != graph["spec"]["source"]["sha256"]):
            raise ValueError("unbound_receipt")
        return dict(status="ok", source="reload_receipt", simulated=receipt["simulated"],
                    exploratory=False, **audit_v4_conservation(graph, receipt["fluxes"]))
    except (OSError, KeyError, TypeError, ValueError):
        return dict(status="ok", reason="missing_or_invalid_solution_evidence",
                    **audit_v4_conservation(graph, {}))
