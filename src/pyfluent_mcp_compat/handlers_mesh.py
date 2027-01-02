"""Extracted L2 (mesh/geometry) tool handlers for OmpMcpServer."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omp_platform.geometry import audit_step_file, clean_step_non_ascii
from omp_platform.meshing import audit_mesh_h5, evaluate_mesh_quality
from omp_platform.project.manager import verify_live_project
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.store._publication import Publication
from omp_platform.store._publish_files import destination
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

if TYPE_CHECKING:
    from .server import OmpMcpServer

MESH_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "geometry_audit",
        "udf_audit",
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
    if name == "udf_audit":
        source = server._confine(args["source_path"], must_exist=True)
        if not source.is_file():
            return dict(status="error", error_code="invalid_udf_source")
        if source.suffix.lower() not in {".c", ".h"}:
            return dict(status="error", error_code="binary_udf_forbidden")
        from omp_platform.udf.ast_sandbox import audit_source

        audit = audit_source(source)
        return dict(status="ok", source_sha256=audit.source_sha256, verdict=audit.verdict.value,
                    audit_stage="ast_sandbox_v1", violations=list(audit.violations),
                    ast_sandbox_ready="UDF_AST_UNAVAILABLE" not in audit.violations)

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
            require_grant=server._has_spec(store),
            block_when_interrupted=True,
        )
        if denied is not None:
            return denied
        integrity = store.verify_spec_snapshot_integrity()
        if error := server._snapshot_error(store, integrity):
            return error
        store.require_task_not_stopped(integrity)
        store.require_external_clear(continuing=True)
        safe_src = server._confine(args["step_path"], must_exist=True)
        out_name = args.get("output_name", f"{safe_src.stem}_ascii{safe_src.suffix}")
        rel = 'setup/geometry/' + out_name
        try:
            valid_output = '/' not in out_name and destination(store.run_dir, rel) != safe_src
        except RunStoreError:
            valid_output = False
        if not valid_output:
            return {"status": "error", "error_code": "invalid_output_name",
                    "next_step": "Choose a distinct portable file name without path separators or reserved names."}
        with Publication(store, 'geometry', 'geometry_prepare', target=rel) as pub:
            candidate = pub.stage / 'prepared.step'
            cleaned = clean_step_non_ascii(safe_src, candidate)
            pub.dependencies = {'source_sha256': cleaned['source_sha256']}
            pub.add(rel, 'prepared_geometry', path=candidate, expected_sha256=cleaned['cleaned_sha256'])
            art, = pub.commit()
        return {"status": "ok", **cleaned, "artifact": art}

    if name == "mesh_audit":
        result: dict[str, Any] = {"status": "ok"}
        feedback = args.get("profile") == "low_re_feedback"
        if (feedback or "run_dir" in args) and store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        metric_keys = ("min_cell_volume", "min_orthogonal_quality", "max_skewness", "max_aspect_ratio")
        metrics = {k: args[k] for k in metric_keys if k in args}
        if store and not args.get("h5_path") and not metrics and "boundary_areas" not in args:
            from omp_platform.meshing.binding import audit_mesh_receipt

            integrity = store.verify_spec_snapshot_integrity()
            if error := server._snapshot_error(store, integrity):
                return error
            if feedback:
                from omp_platform.meshing.feedback import wall_feedback

                try:
                    return {**wall_feedback(store), "persisted": False}
                except ValueError as exc:
                    if not str(exc).isidentifier():
                        raise
                    return dict(status="error", error_code=str(exc), persisted=False,
                                next_step="Inspect run_status and the committed solution's wall evidence before using feedback.")
            spec = integrity.get("spec") or {}
            if spec.get("mesh_intent"):
                server._confine(store.run_dir.parent.parent, must_exist=True)
                verify_live_project(store, integrity)
                if args.get("profile") and args["profile"] != spec["mesh_intent"]["recipe"]["profile"]:
                    return {"status": "error", "error_code": "mesh_profile_mismatch",
                            "next_step": "Omit profile to review the frozen mesh profile without changing it."}
            from omp_platform.post.assessment import assess_facts
            from omp_platform.post.facts import read_assessment_facts
            from omp_platform.post.outcomes import project_result
            facts = read_assessment_facts(store, depth='full')
            handoff = audit_mesh_receipt(facts, facts.spec)
            review = assess_facts(facts, scope='mesh')
            if review['validity'] == 'stale':
                return dict(status='error', error_code='basis_changed', assessment=review)
            result = project_result(name, dict(status="ok", persisted=False, handoff=handoff), assessment=review)
            if store.get_kv("domain_handoff"):
                from omp_platform.meshing.native_qualification import review as qualify_mesh
                try:
                    result["qualification"] = qualify_mesh(store, handoff, _domain_profile())
                except (ValueError, OSError, RuntimeError, ArithmeticError, TypeError, KeyError, IndexError,
                        AttributeError, ImportError) as exc:
                    result["qualification"] = dict(mesh_qualified=False, solver_ready=False,
                                                   physical_verdict=Verdict.UNKNOWN.value, reason=str(exc))
                for field in ("mesh_qualified", "solver_ready", "physical_verdict"):
                    result[field] = result["qualification"][field]
            return result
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
            required_action=None,
            require_grant=False,
            block_when_interrupted=True,
        )
        if denied is not None:
            return denied
        if not server.backend.connected:
            return {"status": "error", "error_code": "not_connected", "message": "Backend is not connected.",
                    "next_step": "Check run_status. Only connect to this Run if the task includes solver work."}
        if server._bound_run_dir != store.run_dir:
            return {"status": "error", "error_code": "session_bound_to_other_run",
                    "message": "Disconnect, then connect with the target run_dir before switching."}
        if store.get_kv("solve_job"):
            return {"status": "error", "error_code": "run_reserved_for_job",
                    "next_step": "Inspect the existing Job with solve_monitor. Do not switch its session."}
        switch = getattr(server.backend, "switch_to_solver", None)
        if not callable(switch):
            return {"status": "unavailable", "error_code": "action_unsupported",
                    "message": "This backend cannot switch to solver mode."}
        store.require_external_clear(continuing=True)
        integrity = store.verify_spec_snapshot_integrity()
        if error := server._snapshot_error(store, integrity):
            return error
        store.require_task_not_stopped(integrity)
        denied = server._require_authorized_write(
            store,
            tool_name="switch_to_solver",
            required_action="mesh",
            block_when_interrupted=False,
        )
        if denied is not None:
            return denied
        grant = store.get_active_grant()
        if not grant:
            return {"status": "error", "error_code": "permission_denied"}
        store.verify_execution_interval(grant["grant_id"], ["mesh"])
        reply = switch()
        if (not isinstance(reply, dict) or reply.get("status", "ok") != "ok"
                or reply.get("mode") != "solver" or type(reply.get("switched")) is not bool):
            return {"status": "error", "error_code": "solver_transition_unverified",
                    "next_step": "Solver mode was not confirmed. Inspect the owned session before proceeding."}
        backend_res = {"mode": "solver", "switched": reply["switched"]}
        if reply.get("note") == "already_in_solver_mode":
            backend_res["note"] = reply["note"]
        result = {"status": "ok", **backend_res, "session_id": server.session_id}
        if not reply["switched"] and store.get_kv("solver_mode") == "solver":
            return result
        store.set_kv("solver_mode", "solver")
        store.append_event(
            phase="baseline",
            action="switch_to_solver",
            target="backend",
            mutating=True,
            status="ok",
            detail={"session_id": server.session_id, **backend_res},
        )
        return result

    return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled mesh tool: {name}"}


def _domain_profile():
    from .profile import DEFAULT_PROFILE, verify_profile
    return verify_profile(DEFAULT_PROFILE, expected_tools_path=DEFAULT_PROFILE.with_name("expected-tools.json"))


def qualify_domain(store, *, verify_only):
    from omp_platform.meshing.native_qualification import inspect_import, reopen
    from .server import OmpMcpServer
    from .universal import reopen_mesh_only
    if not verify_only and not store.get_kv("domain_cold"):
        path, first, _, _ = inspect_import(store, _domain_profile())
        reopen(store, path, first, reopen_mesh_only)
    audit = OmpMcpServer(allowed_roots=[store.run_dir.parent.parent]).call_tool(
        "mesh_audit", dict(run_dir=str(store.run_dir)))
    if audit.get("status") != "ok" or not audit.get("qualification"):
        raise ValueError(audit.get("error_code", "mesh_audit_failed"))
    result = audit["qualification"]
    return dict(status="ok" if result["mesh_qualified"] else "blocked",
                mesh_audit=audit["handoff"]["verdict"], **result)
