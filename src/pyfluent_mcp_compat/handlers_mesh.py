"""Extracted L2 (mesh/geometry) tool handlers for OmpMcpServer."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from omp_platform.geometry import audit_step_file, clean_step_non_ascii
from omp_platform.meshing import audit_mesh_h5, evaluate_mesh_quality
from omp_platform.project.manager import verify_live_project
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

if TYPE_CHECKING:
    from .server import OmpMcpServer

MESH_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "geometry_audit",
        "geometry_prepare",
        "mesh_audit",
        "switch_to_solver",
    }
)


def handle_mesh_tool(
    server: OmpMcpServer,
    name: str,
    args: dict[str, Any],
    store: RunStore | None,
) -> dict[str, Any]:
    """Dispatch L2 geometry and meshing tools."""
    if name == "geometry_audit":
        safe_step = server._confine(args["step_path"], must_exist=True)
        return {"status": "ok", **audit_step_file(safe_step)}

    if name == "geometry_prepare":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        denied = server._require_authorized_write(
            store,
            required_action="mesh",
            tool_name="geometry_prepare",
            require_grant=bool(store.get_kv("spec_snapshot_sha256")),
            block_when_interrupted=True,
        )
        if denied is not None:
            return denied
        safe_src = server._confine(args["step_path"], must_exist=True)
        out_name = Path(str(args.get("output_name") or f"{safe_src.stem}_ascii{safe_src.suffix}")).name
        if not out_name or out_name in {".", ".."}:
            return {"status": "error", "error_code": "invalid_output_name", "message": "Invalid output_name."}
        geom_dir = store.run_dir / "setup" / "geometry"
        geom_dir.mkdir(parents=True, exist_ok=True)
        dst = resolve_confined_path(geom_dir / out_name, [geom_dir], must_exist=False)
        cleaned = clean_step_non_ascii(safe_src, dst)
        art = store.register_artifact(path=dst, role="prepared_geometry", producer="geometry_prepare")
        return {"status": "ok", **cleaned, "artifact": art}

    if name == "mesh_audit":
        result: dict[str, Any] = {"status": "ok"}
        if args.get("profile") == "low_re_feedback":
            from omp_platform.meshing.feedback import wall_feedback

            if not store:
                return {"status": "error", "error_code": "run_not_found"}
            return {**wall_feedback(store), "persisted": False}
        metric_keys = ("min_cell_volume", "min_orthogonal_quality", "max_skewness", "max_aspect_ratio")
        metrics = {k: args[k] for k in metric_keys if k in args}
        if args.get("run_dir") and not args.get("h5_path") and not metrics:
            from omp_platform.meshing.binding import audit_mesh_receipt

            if not store:
                return {"status": "error", "error_code": "run_not_found"}
            integrity = store.verify_spec_snapshot_integrity()
            if not integrity["ok"]:
                return {"status": "error", "error_code": integrity["error_code"], "message": integrity["reason"]}
            spec = integrity.get("spec") or {}
            if spec.get("mesh"):
                server._confine(store.run_dir.parent.parent, must_exist=True)
                verify_live_project(store, integrity)
                if args.get("profile") and args["profile"] != spec["mesh"]["profile"]:
                    return {"status": "error", "error_code": "mesh_profile_mismatch"}
            return dict(status="ok", persisted=False, handoff=audit_mesh_receipt(store, spec))
        result["handoff"] = dict(verdict=Verdict.UNKNOWN.value, reason="committed_mesh_receipt_required")
        if args.get("h5_path"):
            safe_h5 = server._confine(args["h5_path"], must_exist=True)
            result["h5_audit"] = audit_mesh_h5(safe_h5, declared_unit=args.get("declared_unit"))
            if args.get("profile") and args.get("declared_unit") == "m":
                from omp_platform.meshing import measured_mesh_quality

                result["measured"] = measured_mesh_quality(safe_h5, profile=args["profile"])
        if metrics or not args.get("h5_path"):
            audit = evaluate_mesh_quality(metrics, profile=str(args.get("profile", "internal-steady-rans")))
            audit["evidence_source"] = "caller_supplied"
            audit["threshold_verdict"] = audit["overall_verdict"]
            if audit["overall_verdict"] == MECHANICAL_MAX_VERDICT.value:
                audit["overall_verdict"] = Verdict.UNKNOWN.value
            result["quality_audit"] = audit
        result["persisted"] = False
        return result

    if name == "switch_to_solver":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        denied = server._require_authorized_write(
            store,
            tool_name="switch_to_solver",
            required_action="mesh",
            block_when_interrupted=True,
        )
        if denied is not None:
            return denied
        if not server.backend.connected:
            return {"status": "error", "error_code": "not_connected", "message": "Backend is not connected."}
        backend_res: dict[str, Any] = {"mode": "solver", "switched": False}
        if hasattr(server.backend, "switch_to_solver") and callable(server.backend.switch_to_solver):
            backend_res = server.backend.switch_to_solver()
        store.set_kv("solver_mode", str(backend_res.get("mode", "solver")))
        store.append_event(
            phase="baseline",
            action="switch_to_solver",
            target="backend",
            mutating=True,
            status="ok",
            detail={"session_id": server.session_id, **backend_res},
        )
        return {"status": "ok", **backend_res, "session_id": server.session_id}

    return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled mesh tool: {name}"}
