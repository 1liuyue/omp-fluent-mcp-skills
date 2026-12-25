"""Extracted L4 (post-processing/audit) tool handlers for OmpMcpServer."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omp_platform.physics import audit_yplus, compare_field_coverage, compute_gci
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
        vals = args["values"]
        limit = int(args.get("sample_limit", 5))
        return {
            "status": "ok",
            "sample": sample_vector_rows(vals, limit=limit),
            "stats": finite_stats(vals),
        }

    if name == "flux_audit":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        integrity = store.verify_spec_snapshot_integrity()
        if not integrity["ok"]:
            return {
                "status": "error",
                "error_code": str(integrity.get("error_code", "spec_snapshot_invalid")),
                "message": str(integrity.get("reason", "Frozen spec snapshot integrity check failed.")),
                "spec_integrity": {k: v for k, v in integrity.items() if k != "spec"},
            }
        spec_obj = integrity.get("spec")
        if not isinstance(spec_obj, dict):
            return {"status": "ok", "overall_verdict": Verdict.UNKNOWN.value, "reason": "missing_spec_snapshot"}
        if (spec_obj.get("schema_version") == 2 or spec_obj.get("execution") == "regional_solve") and not args.get(
            "observed_metrics"
        ):
            return {"status": "ok", **audit_run_flux(store, spec_obj)}
        return {
            "status": "ok",
            "source": "caller_supplied",
            "exploratory": True,
            **reconcile_post_solve(spec_obj, dict(args.get("observed_metrics") or {})),
        }

    if name == "validation_audit":
        mode = str(args["mode"]).strip().lower()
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
                    phi_coarse=float(args["phi_coarse"]),
                    phi_medium=float(args["phi_medium"]),
                    phi_fine=float(args["phi_fine"]),
                    r21=float(args["r21"]),
                    r32=float(args["r32"]),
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
