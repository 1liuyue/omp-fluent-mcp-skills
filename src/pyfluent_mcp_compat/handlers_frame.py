"""Extracted L0 (env) and L1 (frame) tool handlers for OmpMcpServer."""
from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from omp_platform.jobs.supervision import check_budget, host_budget_advisory
from omp_platform.memory.context import open_memory
from omp_platform.memory.history import summary_receipt
from omp_platform.memory.orchestrator import STAGES, recommend
from omp_platform.physics import operating_scales
from omp_platform.project import ArtifactView, compute_required_actions
from omp_platform.project.manager import init_run_at_path, verify_live_project
from omp_platform.store import RunStore
from omp_platform.tx.permissions import required_solve_actions
from omp_platform.tx.simulation_spec import SimulationSpec

from .catalog import TOOL_CATALOG
from .layers import validate_layer_name
from .profile import DEFAULT_PROFILE, capability_matrix, profile_status

if TYPE_CHECKING:
    from .server import OmpMcpServer

FRAME_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "env_probe",
        "memory_query",
        "create_run",
        "run_status",
        "case_inspect",
        "api_discover",
        "physics_check",
        "set_workflow_phase",
        "grant_manage",
        "connect",
        "disconnect",
    }
)


def handle_frame_tool(
    server: OmpMcpServer,
    name: str,
    args: dict[str, Any],
    store: RunStore | None,
) -> dict[str, Any]:
    """Dispatch L0 env and L1 frame tools."""
    # --- L0: env ---
    if name == "env_probe":
        lock_arg = args.get("profile_lock_path")
        safe_lock = server._confine(lock_arg, must_exist=False) if lock_arg else None
        prof = profile_status(safe_lock) if safe_lock is not None else None
        return {
            "status": "ok",
            "session_id": server.session_id,
            "python": sys.version.split()[0],
            "backend_connected": server.backend.connected,
            "backend_name": getattr(server.backend, "backend_name", "unknown"),
            "backend_status": getattr(server.backend, "backend_status", "unknown"),
            "backend_mode": server.backend_mode,
            "tool_count": len(TOOL_CATALOG),
            "profile": prof,
            "memory": server._recommend("env"),
        }

    if name == "memory_query":
        if "run_dir" in args and store is None:
            return {"status": "error", "error_code": "run_not_found"}
        project = server._confine(args["project_dir"], must_exist=True) if "project_dir" in args else None
        try:
            context = open_memory(
                server.memory_root,
                run=store,
                project_dir=project,
                allowed_roots=server.allowed_roots,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            return {"status": "error", "error_code": getattr(exc, "code", "memory_context_unavailable")}
        mem = context.cards
        mode = str(args.get("mode", "l0")).strip().lower()
        if mode == "history":
            if store is None:
                return {"status": "error", "error_code": "run_required"}
            return dict(status="ok", mode=mode, items=store.memory_history())
        if mode == "l0":
            return {"status": "ok", "mode": "l0", "items": mem.build_l0_index()}
        if mode == "l1":
            stage = str(args.get("stage") or "").strip().upper() or None
            if store and not stage and not args.get("query"):
                stage = STAGES.get(store.get_session_layer(server.session_id))
            ranking = args.get("ranking", "hybrid")
            if ranking == "hybrid" and stage in STAGES.values() and not args.get("query") and (store or project):
                return dict(recommend(context, stage, top_k=int(args.get("top_k", 5))), mode="l1")
            return {
                "status": "ok",
                "mode": "l1",
                "items": mem.recall_l1(
                    ranking=ranking,
                    stage=stage,
                    query=args.get("query"),
                    context=context.task,
                    top_k=int(args.get("top_k", 5)),
                ),
            }
        if mode == "l2":
            return {"status": "ok", "mode": "l2", "card": mem.read_l2(str(args["card_id"]))}
        if mode == "pitfalls":
            return {
                "status": "ok",
                "mode": "pitfalls",
                "items": mem.recall_pitfalls(
                    context=context.task,
                    error_text=args.get("error_text"),
                    code_snippet=args.get("code_snippet"),
                    solver_type=args.get("solver_type"),
                    turbulence=args.get("turbulence"),
                    error_code=args.get("error_code"),
                    top_k=int(args.get("top_k", 2)),
                ),
            }
        return {"status": "error", "error_code": "invalid_mode", "message": f"Unsupported mode: {mode}"}

    # --- L1: frame ---
    if name == "create_run":
        target = server._confine(args["run_dir"])
        if target.parent.name == "runs":
            server._confine(target.parent.parent, must_exist=True)
        result = init_run_at_path(
            target,
            decision=str(args.get("decision", "unspecified")),
            run_id=args.get("run_id"),
            from_parent=args.get("parent_run_id"),
            parent_checkpoint_sha256=args.get("parent_checkpoint_sha256"),
        )
        created = RunStore(target)
        result["memory"] = server._recommend("frame", created)
        created.append_event(
            phase="frame",
            action="memory_recommend",
            target="create_run",
            mutating=False,
            status=result["memory"]["status"],
            detail=summary_receipt(result["memory"]),
        )
        return result

    if name == "run_status":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        return {
            "status": "ok",
            "session_id": server.session_id,
            "active_layer": store.get_session_layer(server.session_id),
            "run_meta": store.get_run_meta(flush_projections=False),
            "active_grant": store.get_active_grant(),
            "solve_job": store.get_kv("solve_job"),
            "gates": store.list_gates(),
            "transactions": store.list_transactions(),
            "artifacts": store.list_artifacts(),
        }

    if name == "case_inspect":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        view = ArtifactView(store.run_dir)
        return dict(status="ok", **view.inspect(verify_hashes=bool(args.get("verify_hashes", False))))

    if name == "api_discover":
        q = str(args.get("query", "")).strip().lower()
        if args.get("path") == "simulation_spec":
            return {"status": "ok", "source": "simulation_spec", "schema": SimulationSpec.model_json_schema()}
        if args.get("path") == "simulation_spec.v3":
            from omp_platform.tx.regional_spec import RegionalSpec

            return dict(
                status="ok",
                source="simulation_spec.v3",
                route="spec_only",
                opt_in_routes=["regional_setup", "regional_solve"],
                schema=RegionalSpec.model_json_schema(),
            )
        path = args.get("path") or ""
        def regional_evidence(matrix):
            bound = server._bound_run_dir
            if bound is None:
                return dict(status="UNKNOWN", reason="explicit_run_required", scopes=[], rejected=[])
            from .regional_qualification import regional_matrix
            return regional_matrix(DEFAULT_PROFILE, dimension=matrix["dimension"], mode=matrix["mode"],
                                   backend_status=server.backend.backend_status, allowed_roots=server.allowed_roots,
                                   runs=[bound])

        if path == "capabilities" or path.startswith("capabilities."):
            from omp_platform.tx.capabilities import capability_qualification_status, list_capabilities

            category = path.split(".", 1)[1] if "." in path else None
            caps = list_capabilities(category=category, query=q or None)
            matrix = capability_matrix(
                DEFAULT_PROFILE,
                include_capabilities=True,
                dimension=args.get("dimension", server._session_config.get("dimension", 3)),
                mode=args.get("mode", "solver"),
                backend_status=server.backend.backend_status,
            )
            op_states = {row["operation"]: row for row in matrix["operations"]}
            regional = regional_evidence(matrix)
            reg_states = {
                key: dict(state=row["state"], evidence=row["run_id"], dimension=row["scope"]["dimension"],
                          tx_id=row.get("tx_id"), receipt_sha256=row.get("receipt_sha256"),
                          case_verdict=row["verdict"], flux_verdict=row["verdict"])
                for row in regional["scopes"] for key in row.get("operations", [])
            }
            qualified_caps = capability_qualification_status(
                list_capabilities(),
                operation_states=op_states, regional_states=reg_states,
                dimension=matrix["dimension"], mode=matrix["mode"],
                backend_status=server.backend.backend_status,
            )
            requested = {c["capability_id"] for c in caps}
            qualified_caps = [c for c in qualified_caps if c["capability_id"] in requested]
            return {
                "status": "ok",
                "source": "capability_registry",
                "count": len(qualified_caps),
                "dimension": matrix["dimension"],
                "mode": matrix["mode"],
                "profile_status": matrix["profile_status"],
                "profile_sha256": matrix["profile_sha256"],
                "capabilities": qualified_caps,
                "regional_qualifications": regional,
            }
        if (path == "settings" or path.startswith("settings.")) and not args.get("capabilities"):
            from .settings_schema import discover_settings

            if args.get("mode", "solver") != "solver":
                return dict(status="unavailable", reason="solver_schema_only")
            return discover_settings(path, q)
        if args.get("capabilities") or args.get("path"):
            matrix = capability_matrix(
                DEFAULT_PROFILE,
                dimension=args.get("dimension", server._session_config.get("dimension", 3)),
                mode=args.get("mode", "solver"),
                backend_status=server.backend.backend_status,
            )
            term = str(args.get("path") or q).lower()
            matrix["operations"] = [
                row for row in matrix["operations"] if term in row["operation"] or term in row["path"]
            ]
            if not term or "regional" in term or any(row["operation"] == "regional_setup" for row in matrix["operations"]):
                matrix["regional_qualifications"] = regional_evidence(matrix)
            return {"status": "ok", "source": "host_profile_receipts", **matrix}
        matches = [
            {"name": s.name, "layer": s.layer, "access": s.access, "description": s.description}
            for s in TOOL_CATALOG
            if not q or q in s.name.lower() or q in s.description.lower()
        ]
        return {"status": "ok", "source": "tool_catalog", "count": len(matches), "matches": matches}

    if name == "physics_check":
        optional_kwargs: dict[str, Any] = {}
        for opt_key in (
            "area_m2",
            "target_yplus",
            "speed_of_sound_m_s",
            "delta_density_kg_m3",
            "gravity_m_s2",
            "specific_heat_j_kg_k",
            "thermal_conductivity_w_m_k",
        ):
            if args.get(opt_key) is not None:
                optional_kwargs[opt_key] = float(args[opt_key])
        res = operating_scales(
            velocity_m_s=float(args["velocity_m_s"]),
            length_m=float(args["length_m"]),
            density_kg_m3=float(args["density_kg_m3"]),
            viscosity_pa_s=float(args["viscosity_pa_s"]),
            **optional_kwargs,
        )
        return {"status": "ok", "scales": res}

    if name == "set_workflow_phase":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        layer = validate_layer_name(str(args["layer"]))
        if layer not in STAGES:
            return {"status": "ok", **store.set_session_layer(server.session_id, layer)}
        memory = server._recommend(layer, store)
        receipt = summary_receipt(memory)
        phase = store.set_session_layer(server.session_id, layer, memory=receipt)
        return {"status": "ok", **phase, "memory": memory}

    if name == "grant_manage":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        action = str(args.get("action", "propose")).strip().lower()
        if action == "propose":
            integrity = store.verify_spec_snapshot_integrity()
            spec = integrity.get("spec") if integrity.get("ok") else None
            requested_actions = args.get("allow_actions")
            if requested_actions is None and isinstance(spec, dict) and spec.get("schema_version") in (2, 3):
                requested_actions = compute_required_actions(spec)
            res = store.propose_grant(
                scope=str(args.get("scope", "write-approved")),
                allow_actions=requested_actions,
                proposed_by=f"mcp:{server.session_id}",
            )
            out = {"status": "ok", **res}
            if isinstance(spec, dict) and spec.get("resource_limits"):
                out["host_budget_advisory"] = host_budget_advisory(
                    store.run_dir,
                    spec["resource_limits"],
                    cell_count=(spec.get("source") or {}).get("cell_count"),
                )
            return out
        if action == "revoke":
            res = store.revoke_active_grant(reason=str(args.get("reason", "mcp_revoke")))
            return {"status": "ok", **res}
        return {
            "status": "error",
            "error_code": "self_approval_forbidden",
            "message": "MCP cannot activate grants; use out-of-band `omp-fluent grant approve`.",
        }

    if name == "connect":
        req_run = server._confine(args["run_dir"], must_exist=False) if args.get("run_dir") else None
        if (
            server.backend.connected
            and server._bound_run_dir is not None
            and req_run is not None
            and req_run != server._bound_run_dir
        ):
            return {
                "status": "error",
                "error_code": "session_bound_to_other_run",
                "message": f"Backend session is bound to {server._bound_run_dir}; disconnect before connecting to {req_run}.",
            }
        spec: dict[str, Any] = {}
        if server.backend.backend_status == "available" and store is None:
            return {"status": "error", "error_code": "run_required"}
        if store is not None:
            job = store.get_kv("solve_job")
            if job and (job["state"] != "running" or job.get("worker") != server.worker_id):
                return {"status": "error", "error_code": "run_reserved_for_job"}
            if job:
                grant = store.get_active_grant()
                if not grant or job["grant_id"] != grant["grant_id"]:
                    return {"status": "error", "error_code": "permission_denied"}
            integrity = store.verify_spec_snapshot_integrity()
            if server.backend.backend_status == "available" or store.run_dir.parent.name == "runs":
                server._confine(store.run_dir.parent.parent, must_exist=True)
                verify_live_project(store, integrity)
            spec = integrity.get("spec") or {}
        if spec.get("schema_version") == 3:
            if spec.get("execution") == "regional_solve" and not server.worker_id:
                return dict(status="error", error_code="regional_worker_required")
            if server.backend.backend_status != "available":
                return dict(status="unavailable", error_code="live_solver_required")
        if server.backend.backend_status == "available" and store is not None:
            actions = set(required_solve_actions(spec, delivery=bool(job)))
            if spec.get("schema_version") == 3:
                actions.update(set(compute_required_actions(spec)) - {"deliver"})
            for action in sorted(actions):
                denied = server._require_authorized_write(store, required_action=action, tool_name=name)
                if denied:
                    return denied
            if not server.backend.connected:
                check_budget(
                    store.run_dir,
                    spec.get("resource_limits", {}),
                    0,
                    admission=True,
                    cell_count=(spec.get("source") or {}).get("cell_count"),
                )
        source = spec.get("source", {})
        dim = args.get("dimension", server._session_config.get("dimension", source.get("dimension", 3)))
        cores = args.get("cores", server._session_config.get("cores", 1))
        if (
            type(dim) is not int
            or dim not in (2, 3)
            or dim != source.get("dimension", dim)
            or type(cores) is not int
            or cores < 1
            or args.get("mode", "solver") != "solver"
            or cores > spec.get("resource_limits", {}).get("max_cores", cores)
        ):
            return {"status": "error", "error_code": "invalid_session_config"}
        config = {"dimension": dim, "cores": cores, "mode": "solver"}
        if server.backend.connected and config != server._session_config:
            return {"status": "error", "error_code": "session_config_mismatch"}
        res = server.backend.connect(dimension=dim, processor_count=cores, work_dir=req_run)
        if req_run is not None:
            server._bound_run_dir = req_run
        server._session_config = config
        return {
            "status": "ok",
            **res,
            **config,
            "bound_run_dir": str(server._bound_run_dir) if server._bound_run_dir else None,
        }

    if name == "disconnect":
        res = server.backend.disconnect()
        server._bound_run_dir = None
        server._session_config = {}
        return {"status": "ok", **res}

    return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled frame tool: {name}"}
