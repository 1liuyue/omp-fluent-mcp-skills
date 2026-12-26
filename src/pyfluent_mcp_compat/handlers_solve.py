"""Extracted L3 (solve/transaction/recovery) tool handlers for OmpMcpServer."""
from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omp_platform.convergence.diagnostics import monitor_diagnosis
from omp_platform.jobs.supervision import host_budget_advisory
from omp_platform.memory.incidents import frozen_step, incident_advice
from omp_platform.post.solve_evidence import terminal_observation
from omp_platform.tx.permissions import required_solve_actions
from omp_platform.project.manager import verify_live_project
from omp_platform.recovery import RecoveryStateMachine
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx import SagaExecutor, compile_transaction_plan
from omp_platform.verdicts import Verdict
from omp_platform.tx.vof_probe import PROBES, parent

from .backends.steady import stage_result
from .profile import DEFAULT_PROFILE, capability_matrix

if TYPE_CHECKING:
    from .server import OmpMcpServer

SOLVE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "cfd_transaction",
        "solve_monitor",
        "solve_control",
        "recovery_diagnose",
        "recover_tx",
    }
)


def _vof_unavailable():
    return dict(status="unavailable", error_code="vof_phase_binding_unverified",
                reason="SP0 VOF iteration is unqualified. Check regional-preflight for separate initialization evidence.")


def _handle_cfd_transaction(server: OmpMcpServer, args: dict[str, Any], store: RunStore | None) -> dict[str, Any]:
    if store is None:
        return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
    executor = SagaExecutor(store, server.backend, progress_lease=server.progress_lease)
    layer = store.get_session_layer(server.session_id)
    patch_scope = str(args.get("patch_scope", layer)).strip().lower()
    patch = args.get("patch")
    if not isinstance(patch, dict):
        return {"status": "error", "error_code": "invalid_patch", "message": "patch must be an object"}
    required_layer = "mesh" if patch.keys() & {"build_mesh", "register_boundary_areas"} else "solve"
    if layer != required_layer or patch_scope != required_layer:
        return {
            "status": "error",
            "error_code": "layer_blocked",
            "message": f"Operation requires {required_layer} layer and matching patch_scope.",
            "session_id": server.session_id,
            "active_layer": layer,
            "suggested_layer": required_layer,
        }
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity["ok"]:
        return {
            "status": "error",
            "error_code": integrity["error_code"],
            "message": integrity["reason"],
            "spec_integrity": {k: v for k, v in integrity.items() if k != "spec"},
        }
    if server.backend.backend_status != "simulated" or store.run_dir.parent.name == "runs":
        verify_live_project(store, integrity)

    spec = integrity.get("spec") or {}
    if store.get_kv("study"):
        return {"status": "error", "error_code": "study_control_not_executable"}
    if "study_point" in spec:
        from omp_platform.studies.adaptive import require_candidate
        from omp_platform.studies.study import validate_binding

        control, definition = validate_binding(store, spec["study_point"])
        require_candidate(control, definition, spec["study_point"], layer)
        if (
            layer == "solve"
            and "iteration_window" in spec["study_point"]
            and not args.get("dry_run", False)
            and not server.worker_id
        ):
            raise ValueError("study_requires_segmented_worker")
        if patch not in ({"build_mesh": True}, {"solve_spec": True}):
            return {"status": "error", "error_code": "immutable_design_point"}
    regional = spec.get("schema_version") == 3
    if (not args.get("dry_run") and (regional or server.backend.backend_status != "simulated")
            and patch.keys() & (PROBES | {"initialize_vof", "solve_spec", "regional_setup"})):
        for action in required_solve_actions(spec):
            denied = server._require_authorized_write(store, required_action=action, tool_name="cfd_transaction")
            if denied:
                return denied
    if regional:
        if layer == "solve" and spec.get("vof") and len(patch) == 1 and patch.keys() & (PROBES | {"initialize_vof"}):
            key = next(iter(patch))
        elif layer == "mesh" and spec.get("mesh") is not None:
            key = "build_mesh"
        else:
            key = "solve_spec" if spec.get("execution") == "regional_solve" else "regional_setup"
        if patch.keys() != {key} or patch[key] is not True or args.get("expected_readback"):
            return dict(status="error", error_code="unsupported_route", message=f"Use only {key}: true")
        if args.get("boundary_areas") is not None:
            return dict(status="error", error_code="invalid_patch", message="Regional areas are mesh-bound")
        if not args.get("dry_run") and key != "build_mesh":
            if spec.get("vof") and key not in PROBES | {"initialize_vof"}:
                return _vof_unavailable()
            if key in PROBES | {"initialize_vof"} and server.worker_id:
                return dict(status="error", error_code="direct_initialization_only")
            if key == "solve_spec" and not server.worker_id:
                return dict(status="error", error_code="regional_worker_required")
            if server.backend.backend_status != "available" or not server.backend.connected:
                return dict(status="unavailable", error_code="connected_live_solver_required")
    source_path = None
    if regional or patch.keys() & {"load_source", "solve_spec", "build_mesh"}:
        if (
            spec.get("schema_version") not in (2, 3)
            or store.run_dir.parent.name != "runs"
            or not integrity.get("input_manifest_sha256")
        ):
            return {"status": "error", "error_code": "source_not_registered"}
        source = spec["source"]
        project = server._confine(store.run_dir.parent.parent, must_exist=True)
        source_path = resolve_confined_path(project / source["rel_path"], [project / "inputs"], must_exist=True)
        warm = spec.get("study_point", {}).get("parent_id")
        if warm and layer == "mesh":
            raise ValueError("warm point cannot remesh")
        if warm:
            from omp_platform.studies.study import warm_source

            source_path, source = warm_source(store, spec)
            spec = dict(spec, source=source)
        elif "mesh" in spec and layer == "solve":
            from omp_platform.meshing.binding import selected_mesh

            source_path, source = selected_mesh(store, spec)
            # The selected Case is SI. Keep the L2 recipe in the frozen snapshot only.
            spec = dict(spec, source=source)
            spec.pop("mesh")
        if source["kind"] == "case_data" and not warm:
            from omp_platform.post.cff_pair import validate_pair

            data = resolve_confined_path(project / source["data_rel_path"], [project / "inputs"], must_exist=True)
            try:
                validate_pair(source_path, data, spec)
            except (ValueError, OSError, KeyError, IndexError) as exc:
                return {"status": "error", "error_code": "restart_mismatch", "message": str(exc)}
        if server._session_config and server._session_config["dimension"] != source["dimension"]:
            return {"status": "error", "error_code": "invalid_session_config"}
    areas = args.get("boundary_areas")
    cached = store.get_boundary_areas()
    if layer == "solve" and cached and areas is not None and areas != cached:
        return {"status": "error", "error_code": "boundary_area_conflict"}
    try:
        compiled_plan = compile_transaction_plan(
            spec,
            patch,
            registered_source=str(source_path) if source_path else None,
            boundary_areas=cached if layer == "solve" and areas is None else areas,
            strict_missing_areas=True,
        )
        if patch.keys() & PROBES:
            compiled_plan.context['vof_parent'] = parent(store, compiled_plan)
    except ValueError as exc:
        return {"status": "error", "error_code": "invalid_patch", "message": str(exc)}
    if "build_mesh" in patch:
        if server.backend.connected or server.backend.backend_status != "available":
            return {"status": "unavailable", "error_code": "fresh_pyfluent_backend_required"}
        host = capability_matrix(DEFAULT_PROFILE, dimension=3, mode="meshing", backend_status="available")
        if host["profile_status"] not in ("matched_receipts", "sp0_revalidation_required"):
            return {"status": "unavailable", "error_code": host["profile_status"]}
        compiled_plan.context["host"] = {
            k: host[k] for k in ("build_id", "product_version", "profile_sha256", "pyfluent_version")
        }
        from omp_platform.meshing.binding import prior_budget_failure, sizing_advice

        prior = prior_budget_failure(store, integrity["snapshot_file_sha256"], host["profile_sha256"])
        if prior:
            return dict(
                status="error",
                error_code="spec_precheck_blocked",
                message="Final mesh exceeded max_cells. Revise sizing or budget in a new Run.",
                spec_precheck=dict(
                    overall_verdict=Verdict.BLOCKED.value,
                    checks=[prior],
                    repairs=["create_new_run_with_revised_mesh_budget_or_sizing"],
                ),
            )
        if spec["source"]["kind"] == "step":
            import shutil
            from importlib.util import find_spec
            from omp_fluent_mcp.config import load_config
            from omp_platform.meshing.binding import cad_binding

            executable = load_config().freecad_exe or shutil.which("freecadcmd")
            if not executable or not Path(executable).is_file():
                return {"status": "unavailable", "error_code": "freecadcmd_not_found"}
            if spec["mesh"]["method"] == "gmsh-hxt-bl-poly" and find_spec("gmsh") is None:
                return {"status": "unavailable", "error_code": "gmsh_not_installed"}
            params = compiled_plan.ops[0].params
            params["cad"] = cad_binding(source_path, spec, executable)
            compiled_plan.precheck["mesh_sizing"] = sizing_advice(params["cad"], params["recipe"], params["kinds"])
    pre = compiled_plan.precheck
    if pre["overall_verdict"] in {Verdict.BLOCKED.value, Verdict.UNKNOWN.value}:
        return {
            "status": "error",
            "error_code": "spec_precheck_blocked",
            "message": "Patch violates frozen specification or lacks required evidence.",
            "spec_precheck": pre,
        }
    if args.get("simulate_crash_after_apply") and server.backend.backend_status != "simulated":
        return {"status": "error", "error_code": "fault_injection_forbidden"}
    if layer == "solve" and server.backend.backend_status != "simulated":
        matrix = capability_matrix(
            DEFAULT_PROFILE,
            dimension=server._session_config.get("dimension", spec.get("source", {}).get("dimension", 3)),
            mode="solver",
            backend_status=server.backend.backend_status,
        )
        planned_cores = max(1, int(spec.get("resource_limits", {}).get("max_cores", 1)))
        session = server._session_config or {"dimension": matrix["dimension"], "mode": "solver", "cores": planned_cores}
        compiled_plan.context.update({"capabilities": matrix, "session": session})
        verified = {row["operation"] for row in matrix["operations"] if row["available"]}
        missing = sorted({op.op_type for op in compiled_plan.ops} - verified)
        adjustment = next(row["values"] for row in matrix["operations"] if row["operation"] == "set_relaxation")
        allowed = {}
        if (
            isinstance(adjustment, dict)
            and isinstance(adjustment.get("parameters"), dict)
            and adjustment["coupling"] == (spec.get("solution") or {}).get("coupling")
        ):
            allowed = adjustment["parameters"]
        for op in compiled_plan.ops:
            if op.op_type == "set_relaxation" and allowed.get(op.params["name"]) != op.params["value"]:
                missing = sorted(set(missing) | {"set_relaxation"})
            for step in op.params.get("monitor", {}).get("recovery", []):
                active = store.get_active_grant()
                if not step.items() <= allowed.items() or not active or "recover" not in active["allow_actions"]:
                    return {"status": "error", "error_code": "verified_recovery_grant_required"}
        if regional:
            if matrix["profile_status"] not in {"matched_receipts", "sp0_revalidation_required"} or any(
                row["state"] == "unavailable" for row in matrix["operations"] if row["operation"] in missing
            ):
                return dict(status="unavailable", error_code="operation_not_verified", reason=matrix["profile_status"])
            compiled_plan.context.update(regional_setup=True, unverified_operations=missing)
        elif missing:
            active = store.get_active_grant()
            qualification = (
                patch == {"solve_spec": True}
                and server.backend.backend_status == "available"
                and matrix["profile_status"] in {"matched_receipts", "sp0_revalidation_required"}
                and active
                and {"qualify", "solve"} <= set(active["allow_actions"])
                and all(row["state"] != "unavailable" for row in matrix["operations"] if row["operation"] in missing)
            )
            if not qualification:
                return {
                    "status": "unavailable",
                    "error_code": "operation_not_verified",
                    "operations": missing,
                    "reason": matrix["profile_status"],
                }
            compiled_plan.context["qualification_grant"] = active["grant_id"]
    if "solve_spec" in patch and server.backend.backend_status == "simulated" and not args.get("dry_run"):
        return {"status": "unavailable", "error_code": "live_solver_required"}
    expected = args.get("expected_readback")
    if args.get("dry_run", False):
        preview = executor.dry_run(layer=layer, plan=compiled_plan, expected_readback=expected)
        if patch.keys() & PROBES:
            preview["live_execution"] = dict(scope=next(iter(patch)), qualified=False, cores=2,
                                             iterations=compiled_plan.ops[-1].params['iterations'],
                                             required_actions=["solve", "qualify"])
        elif "initialize_vof" in patch:
            preview["live_execution"] = dict(scope="initialization_only", qualified=False,
                                             required_actions=["solve", "qualify"], cutoff_mapping="candidate")
        elif spec.get("vof"):
            preview["live_execution"] = _vof_unavailable()
        # Supplement the digest-bound requirements with current discovery evidence only.
        keys = preview["context"].get("required_stage_qualifications")
        if keys:
            evidence = {}
            if server.backend.backend_status == "available":
                discovery = capability_matrix(DEFAULT_PROFILE, dimension=spec["source"]["dimension"],
                    mode="solver", backend_status="available", include_capabilities=True)
                evidence = {r["operation"]: r["state"] for r in discovery["operations"]}
            preview["stage_qualifications"] = {k: evidence.get(k, "declared_offline") for k in keys}
        if isinstance(spec, dict) and spec.get("resource_limits"):
            preview["host_budget_advisory"] = host_budget_advisory(
                store.run_dir,
                spec["resource_limits"],
                cell_count=(spec.get("source") or {}).get("cell_count"),
            )
        return preview
    sim_crash = bool(args.get("simulate_crash_after_apply", False))
    return executor.execute(
        idempotency_key=str(args["idempotency_key"]),
        layer=layer,
        plan=compiled_plan,
        preview_sha256=str(args["preview_sha256"]),
        expected_readback=expected,
        simulate_crash_after_apply=sim_crash,
        worker=server.worker_id,
    )


def handle_solve_tool(
    server: OmpMcpServer,
    name: str,
    args: dict[str, Any],
    store: RunStore | None,
) -> dict[str, Any]:
    """Dispatch L3 solve, transaction, monitoring, and recovery tools."""
    if name == "cfd_transaction":
        return _handle_cfd_transaction(server, args, store)

    if name == "solve_monitor":
        if args.get("run_dir") and store is None:
            return {"status": "error", "error_code": "run_not_found"}
        observation = terminal_observation(store) if store else None
        if observation and observation.get("stages") and "initial_iteration" not in observation["stages"][0] and observation["stages"][0].get("mode") != "transient":
            spec = store.verify_spec_snapshot_integrity()["spec"]
            for index, (stage, config) in enumerate(zip(observation["stages"], spec["solution"]["stages"], strict=True)):
                if stage.get("mode") == "transient":
                    continue
                path = resolve_confined_path(store.run_dir / "solve" / f"stage-{index}.trn", [store.run_dir], must_exist=True)
                actual = stage_result(path, config["iterations"])
                if actual["last"] != stage["last"] or actual["stop"] != stage["stop"]:
                    return {"status": "error", "error_code": "stage_evidence_mismatch"}
                stage.update(actual, count_source="transcript", transcript_sha256=sha256_file(path))
        job = store.get_kv("solve_job") if store else None
        stages = (observation or {}).get("stages") or []
        batches = stages[-1].get("batches", []) if stages else []
        if job and job.get("state") != "completed":
            diagnosis = dict(monitor_diagnosis(job.get("latest"), job_state=job["state"]), source="worker_sample")
        else:
            last_batch = batches[-1] if (batches and stages[-1].get("mode") != "transient") else None
            diagnosis = dict(monitor_diagnosis(last_batch), source="last_committed")
        transient_summary = None
        if store is not None:
            th_path = store.run_dir / "solve" / "time_history.jsonl"
            if th_path.is_file():
                rows: list[dict[str, Any]] = []
                with th_path.open("r", encoding="utf-8") as fh:
                    for raw_line in fh:
                        line = raw_line.strip()
                        if line:
                            rows.append(json.loads(line))
                tr_stage = next((s for s in reversed(stages) if s.get("mode") == "transient"), None)
                transient_summary = {
                    "time_history_rel_path": "solve/time_history.jsonl",
                    "time_history_sha256": sha256_file(th_path),
                    "sample_count": len(rows),
                    "latest": rows[-1] if rows else None,
                    "tail": rows[-5:],
                    "cfl_check": tr_stage.get("cfl_check") if tr_stage else None,
                    "stats_window": tr_stage.get("stats_window") if tr_stage else None,
                    "spectral_stats": tr_stage.get("spectral_stats") if tr_stage else None,
                }
        out = {
            "last_committed": observation,
            "solve_job": job,
            "diagnosis": diagnosis,
            "status": "ok",
            "connected": server.backend.connected,
            "state": server.backend.read_state() if server.backend.connected else None,
        }
        if transient_summary is not None:
            out["transient"] = transient_summary
        return out

    if name == "solve_control":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        action = str(args.get("action", "")).strip().lower()
        denied = server._require_authorized_write(
            store,
            required_action="solve",
            tool_name="solve_control",
            block_when_interrupted=(
                action != "interrupt"
                and not (
                    action in {"pause", "resume"}
                    and (store.get_kv("solve_job") or {}).get("state") in {"running", "paused"}
                    and all(t["status"] == "pending" for t in store.has_unresolved_transactions())
                )
            ),
        )
        if denied is not None:
            return denied
        job = store.get_kv("solve_job")
        if job and action in {"pause", "resume", "interrupt"}:
            return {"status": "ok", "job": store.transition_solve_job(job["job_id"], action)}
        if action != "interrupt":
            frozen = store.verify_spec_snapshot_integrity().get("spec") or {}
            if frozen.get("vof"):
                return _vof_unavailable()
        if action in {"submit", "retry"}:
            for required in required_solve_actions(frozen, delivery=True):
                denied = server._require_authorized_write(store, required_action=required, tool_name=name)
                if denied:
                    return denied
            if server.backend.backend_status != "available" or server.backend.connected:
                return {"status": "error", "error_code": "idle_live_backend_required"}
            preview = server.call_tool(
                "cfd_transaction",
                {"run_dir": str(store.run_dir), "dry_run": True, "patch": {"solve_spec": True}},
            )
            if preview["status"] != "preview":
                return preview
            grant = store.get_active_grant()
            if not grant:
                return {"status": "error", "error_code": "permission_denied"}
            digest = preview["preview_sha256"]
            job_key = (
                job["job_id"]
                if job and (action == "retry" or job["preview_sha256"] == digest)
                else "job-" + digest[:20]
            )
            job = store.transition_solve_job(job_key, action, grant_id=grant["grant_id"], preview_sha256=digest)
            return {"status": "ok", "job": job}
        if action != "interrupt" and store.get_kv("solve_job"):
            return {"status": "error", "error_code": "run_reserved_for_job"}
        if action == "save_reload":
            cas, dat = server.backend.save_case_data(store.run_dir / "solve" / "final")
            reloaded = server.backend.reload_case_data(cas, dat)
            if not (reloaded.get("reloaded") is True and reloaded.get("finite_ok") is True):
                return {
                    "status": "error",
                    "error_code": "reload_verification_failed",
                    "message": "save_reload failed integrity verification; artifacts were not promoted as final.",
                    "reloaded": reloaded,
                }
            art_cas = store.register_artifact(path=cas, role="final_case", producer="solve_control")
            art_dat = store.register_artifact(path=dat, role="final_data", producer="solve_control")
            receipt = store.run_dir / "solve" / "final" / "reload-receipt.json"
            receipt.write_text(
                json.dumps({"schema_version": 1, **reloaded, "reloaded": True}, indent=2) + "\n",
                encoding="utf-8",
            )
            art_rcpt = store.register_artifact(path=receipt, role="reload_receipt", producer="solve_control")
            return {"status": "ok", "reloaded": reloaded, "artifacts": [art_cas, art_dat, art_rcpt]}
        if action in {"initialize", "hybrid_initialize", "standard_initialize"}:
            method = "standard" if action == "standard_initialize" else "hybrid"
            if not (hasattr(server.backend, "initialize") and callable(server.backend.initialize)):
                return {"status": "error", "error_code": "action_unsupported", "message": "Backend does not support initialize."}
            res = server.backend.initialize(method=method)
            store.append_event(
                phase="execute", action=f"solve_control:{action}", target="backend", mutating=True, status="ok", detail=res
            )
            return {"status": "ok", **res}
        if action == "checkpoint":
            label = f"manual-{secrets.token_hex(4)}"
            ckpt_ref = server.backend.checkpoint(label)
            store.append_event(
                phase="execute",
                action="solve_control:checkpoint",
                target=ckpt_ref,
                mutating=True,
                status="ok",
                detail={"checkpoint_ref": ckpt_ref},
            )
            return {"status": "ok", "checkpoint_ref": ckpt_ref}
        if action == "interrupt":
            if not (hasattr(server.backend, "interrupt") and callable(server.backend.interrupt)):
                return {"status": "error", "error_code": "action_unsupported", "message": "Backend does not support interrupt."}
            res = server.backend.interrupt()
            store.append_event(
                phase="execute", action="solve_control:interrupt", target="backend", mutating=True, status="ok", detail=res
            )
            return {"status": "ok", **res}
        return {"status": "error", "error_code": "invalid_action", "message": f"Unsupported action: {action}"}

    if name == "recovery_diagnose":
        if "commit" in args:
            return {"status": "error", "error_code": "read_only_tool", "message": "Use cfd_transaction patch.recovery"}
        if args.get("run_dir") and store is None:
            return {"status": "error", "error_code": "run_not_found"}
        target_store = store
        if target_store is None and server._bound_run_dir is not None:
            bound_candidate = RunStore(server._bound_run_dir)
            if bound_candidate.db_path.is_file():
                target_store = bound_candidate
        if target_store is not None:
            sm = RecoveryStateMachine.from_dict(target_store.get_recovery_state())
        else:
            sm = RecoveryStateMachine()
        symptom = str(args["symptom"])
        advice = incident_advice(target_store, symptom, root=server.memory_root, allowed_roots=server.allowed_roots)
        remaining = max(0, sm.config.max_attempts - sm.attempts)
        configured = None
        if (
            target_store
            and symptom == "stagnation"
            and "stage_index" in args
            and args.get("has_valid_checkpoint") is True
            and args.get("current_residual") is not None
            and "proposed_changes" not in args
            and advice["next_step"] == "check_frozen_policy"
        ):
            configured = frozen_step(target_store, args["stage_index"], sm.attempts)
        dec = sm.evaluate(
            symptom=symptom,
            current_residual=args.get("current_residual"),
            proposed_changes=args.get("proposed_changes", configured),
            proposed_action=args.get("proposed_action"),
            has_valid_checkpoint=bool(args.get("has_valid_checkpoint", True)),
        )
        if sm.halted and advice["next_step"] != "reconcile_out_of_band":
            advice["next_step"] = "halt"
        if configured and dec.action == "apply_single_variable_recovery":
            advice["frozen_worker_step"] = configured
        review = dec.action == "reject_multi_variable_change" and "proposed_changes" not in args and not configured
        blocked = None
        if advice["next_step"] == "reconcile_out_of_band":
            blocked = "unresolved_transaction"
        elif symptom in ("oscillation", "false_convergence", "divergence") and not sm.halted:
            blocked = "diagnostic_review_required"
        elif dec.action == "apply_single_variable_recovery":
            if args.get("current_residual") is None:
                blocked = "missing_current_residual"
            else:
                try:
                    compile_transaction_plan(
                        {},
                        {
                            "recovery": dict(
                                symptom=symptom,
                                current_residual=args["current_residual"],
                                proposed_changes=args.get("proposed_changes", configured),
                            )
                        },
                    )
                except ValueError:
                    blocked = "invalid_recovery_adjustment"
        if blocked:
            advice.pop("frozen_worker_step", None)
            return dict(
                status="ok",
                action="review_only",
                verdict=Verdict.BLOCKED.value,
                reason=blocked,
                memory=advice,
                persisted=False,
                halted=sm.halted,
                attempt_number=dec.attempt_number,
                details={},
                remaining_attempts=remaining,
            )
        return {
            "status": "ok",
            "action": "review_only" if review else dec.action,
            "memory": advice,
            "verdict": dec.verdict,
            "reason": "no_confirmed_recovery_step" if review else dec.reason,
            "attempt_number": dec.attempt_number,
            "remaining_attempts": remaining,
            "halted": sm.halted,
            "persisted": False,
            "details": dec.details,
        }

    if name == "recover_tx":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        grant = store.get_active_grant()
        if grant is None or grant["scope"] == "read-only":
            return {
                "status": "error",
                "error_code": "permission_denied",
                "message": "Active out-of-band Permission Grant is required to reconcile unknown-interrupted via MCP.",
            }
        return {
            "status": "error",
            "error_code": "oob_cli_required",
            "message": "Clearing unknown-interrupted requires out-of-band CLI: `omp-fluent recover-tx <run_dir> --tx <tx_id> --resolution <...> --operator <human>`.",
        }

    return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled solve tool: {name}"}
