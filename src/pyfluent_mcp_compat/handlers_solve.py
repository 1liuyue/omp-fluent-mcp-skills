"""Extracted L3 (solve/transaction/recovery) tool handlers for OmpMcpServer."""
from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any
from functools import partial

from omp_platform.convergence.criteria import convergence_plan
from omp_platform.convergence.diagnostics import monitor_diagnosis
from omp_platform.jobs.supervision import host_budget_advisory, resource_limits
from omp_platform.memory.incidents import frozen_step, incident_advice
from omp_platform.post.solve_evidence import terminal_observation
from omp_platform.post.transient_progress import transient_summary
from omp_platform.post.trn_parser import stage_result
from omp_platform.tx.binding import BindingError, prepare_execution
from omp_platform.tx.permissions import required_solve_actions
from omp_platform.recovery import RecoveryStateMachine
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.tx import SagaError, SagaExecutor, compile_transaction_plan
from omp_platform.verdicts import Verdict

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


def _prepare(server, store, layer, patch, areas=None):
    from functools import partial
    if store.run_dir.parent.name == 'runs':
        server._confine(store.run_dir.parent.parent, must_exist=True)
    return prepare_execution(store, layer=layer, patch=patch, backend=server.backend,
                             probe=partial(capability_matrix, DEFAULT_PROFILE),
                             session=lambda: server._session_config, areas=areas)


def preview_transaction(server, store, layer, patch, *, expected=None, areas=None):
    """Shared read-only path. A CLI preview does not create a session layer."""
    binding = _prepare(server, store, layer, patch, areas)
    preview = SagaExecutor(store, server.backend, binding=binding).dry_run(
        layer=layer, plan=binding.plan, expected_readback=expected)
    spec = store.verify_spec_snapshot_integrity().get('spec') or {}
    if 'solve_spec' in patch:
        preview['convergence_plan'] = convergence_plan(spec)
    keys = preview['context'].get('required_stage_qualifications')
    if keys:
        evidence = {}
        if server.backend.backend_status == 'available':
            discovery = capability_matrix(DEFAULT_PROFILE, dimension=spec['source']['dimension'],
                                          mode='solver', backend_status='available', include_capabilities=True)
            evidence = {r['operation']: r['state'] for r in discovery['operations']}
        preview['stage_qualifications'] = {k: evidence.get(k, 'declared_offline') for k in keys}
    if resource_limits(spec):
        preview['host_budget_advisory'] = host_budget_advisory(
            store.run_dir, resource_limits(spec), cell_count=(spec.get('source') or {}).get('cell_count'))
    binding.recheck()
    if server.worker_id and 'solve_spec' in patch:
        # Keep the private proof only until launch, never in a Job or a tool response.
        server.worker_preview = (store.run_dir, preview['preview_sha256'], binding)
    return preview


def _not_connected():
    return dict(status="error", error_code="not_connected", message="A direct solver write requires a connection.",
                next_step="Check run_status, then connect with this run_dir before a permitted direct write.")


def _handle_cfd_transaction(server: OmpMcpServer, args: dict[str, Any], store: RunStore | None) -> dict[str, Any]:
    if store is None:
        return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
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
    expected = args.get('expected_readback')
    areas = args.get('boundary_areas')
    if args.get('simulate_crash_after_apply') and server.backend.backend_status != 'simulated':
        return {'status': 'error', 'error_code': 'fault_injection_forbidden'}
    anchor = store.verify_spec_snapshot_integrity()
    if layer == "mesh" and patch == {"build_mesh": True} and patch["build_mesh"] is True and args.get("dry_run"):
        frozen = anchor.get("spec") or {}
        if frozen.get("schema_version") == 4 and server.backend.backend_status == "simulated":
            from omp_platform.project.manager import verify_live_project
            from omp_platform.tx.binding import compute_preview_sha256
            from .fluent242.adapter import frozen_graph
            if error := server._snapshot_error(store, anchor):
                return error
            if areas or expected or not frozen.get("mesh_intent") or not frozen.get("confirmed"):
                raise BindingError("invalid_patch")
            server._confine(store.run_dir.parent.parent, must_exist=True)
            verify_live_project(store, anchor)
            graph = frozen_graph(store)
            if "mesh" not in graph["plan"]:
                raise BindingError("mesh_intent_required")
            payload = dict(layer=layer, run_id=store.run_dir.name, patch=patch, executable=False,
                           snapshot_sha256=anchor["snapshot_file_sha256"],
                           inputs_sha256=anchor["input_manifest_sha256"],
                           context={"required_actions": ["mesh", "qualify"]},
                           compiled_ops=[dict(op_type="mesh", params=frozen["mesh_intent"])])
            if frozen["mesh_intent"].get("recipe"):
                from omp_platform.tx.binding import compile_bound_plan
                plan = compile_bound_plan(store, frozen, patch)
                payload["compiled_ops"] = [op.to_dict() for op in plan.ops]
            return dict(status="preview", **payload, preview_sha256=compute_preview_sha256(payload),
                        host_budget_advisory=host_budget_advisory(store.run_dir, resource_limits(frozen)))
    if (layer == "solve" and (anchor.get("spec") or {}).get("schema_version") == 4
            and (server.worker_id or patch.keys() not in ({"recovery"}, {"save_reload"}, {"initialize"}))):
        if error := server._snapshot_error(store, anchor):
            return error
        from .fluent242 import Fluent242Adapter
        if expected or areas or args.get("simulate_crash_after_apply") or (server.worker_id and patch != {"solve_spec": True}):
            raise BindingError("unsupported_route")
        if not args.get("dry_run"):
            if (not server.worker_id and store.get_kv("solve_job")
                    and not store.transaction_for_key(args.get("idempotency_key"))):
                return _job_refusal("run_reserved_for_job", "The solve Job owns this Run.")
            if denied := server._require_authorized_write(store, required_action="solve", tool_name="cfd_transaction"):
                return denied
            if not args.get("preview_sha256") or not args.get("idempotency_key"):
                raise BindingError("missing_preview_or_idempotency_key")
        adapter = Fluent242Adapter(server.backend, store, api_tree=getattr(server.backend, "api_tree", None))
        if (patch == {"solve_spec": True} and not args.get("dry_run") and not server.worker_id
                and not server.backend.connected and server.backend.backend_status == "available"):
            current = adapter.transaction(patch, job_probe=partial(capability_matrix, DEFAULT_PROFILE))
            if current["preview_sha256"] != args["preview_sha256"]:
                raise BindingError("stale_preview")
            return _not_connected()
        result = adapter.transaction(
            patch, preview_sha256=None if args.get("dry_run") else args["preview_sha256"],
            idempotency_key=args.get("idempotency_key"), progress_lease=server.progress_lease,
            worker=server.worker_id,
            job_probe=partial(capability_matrix, DEFAULT_PROFILE)
            if server.worker_id or (patch == {"solve_spec": True} and not server.backend.connected
                                    and server.backend.backend_status == "available")
            else None)
        if args.get("dry_run"):
            if server.worker_id:
                server.worker_preview = (store.run_dir, result["preview_sha256"], adapter.binding)
            result["host_budget_advisory"] = host_budget_advisory(store.run_dir, resource_limits(anchor["spec"]))
        return result
    if args.get('dry_run'):
        return preview_transaction(server, store, layer, patch, expected=expected, areas=areas)
    binding = _prepare(server, store, layer, patch, areas)
    existing = store.transaction_for_key(args["idempotency_key"])
    if existing and existing.get("status") == "committed":
        denied = server._require_authorized_write(store, required_action=None, tool_name='cfd_transaction', require_grant=False)
        if denied:
            return denied
    else:
        for action in binding.context.get('required_actions') or [layer]:
            denied = server._require_authorized_write(store, required_action=action, tool_name='cfd_transaction')
            if denied:
                return denied
    # Do not direct a controller to connect to a worker's Run. The ledger
    # still verifies ownership at execution and serves historical duplicates.
    reserved = not server.worker_id and store.get_kv("solve_job")
    simulated = server.backend.backend_status == "simulated"
    if (reserved or simulated) and not store.transaction_for_key(args["idempotency_key"]):
        if reserved:
            return _job_refusal("run_reserved_for_job", "The solve Job owns this Run.")
        # Standalone simulators lack the live Saga and anchored Run gates.
        if not store.get_kv("spec_snapshot_sha256"):
            store.require_task_not_stopped({})
        if layer == "solve" and not server.backend.connected:
            return _not_connected()
    executor = SagaExecutor(store, server.backend, binding=binding, progress_lease=server.progress_lease)
    return executor.execute(
        idempotency_key=str(args['idempotency_key']), layer=layer, plan=binding.plan,
        preview_sha256=str(args['preview_sha256']), expected_readback=expected,
        simulate_crash_after_apply=bool(args.get('simulate_crash_after_apply')), worker=server.worker_id)


def handle_solve_tool(
    server: OmpMcpServer,
    name: str,
    args: dict[str, Any],
    store: RunStore | None,
) -> dict[str, Any]:
    """Dispatch L3 solve, transaction, monitoring, and recovery tools."""
    try:
        return _dispatch_solve(server, name, args, store)
    except BindingError as exc:
        return dict(status='unavailable' if exc.unavailable else 'error', error_code=exc.code,
                    message=str(exc), **exc.details)
    except SagaError as exc:
        if exc.code == "not_connected":
            return _not_connected()
        if exc.code in {"idempotency_conflict", "replayed_non_committed"}:
            return dict(status="error", error_code=exc.code, message=str(exc),
                        next_step="Inspect the original transaction with run_status; do not automatically replay it.")
        raise


def _job_refusal(code, message):
    return dict(status="error", error_code=code, message=message,
                next_step="Check solve_monitor for the current Job and owner. Do not start or replay work automatically.")


def _transition_job(store, job_id, action, **options):
    """The ledger owns transition policy; translate its legacy prose refusals at the MCP boundary."""
    try:
        job = store.transition_solve_job(job_id, action, **options)
    except RunStoreError as exc:
        reason = str(exc)
        if reason == "Previous worker is still alive":
            return _job_refusal("previous_worker_alive", reason)
        if reason == "Run has unresolved solver work":
            return _job_refusal("writes_frozen_interrupted", reason)
        if reason in {"Invalid pause/resume transition", "No controllable job", "No matching job"}:
            return _job_refusal("invalid_job_transition", reason)
        if reason.startswith(("Preflight retry requires", "Retry requires", "Retry or resume requires")):
            return _job_refusal("job_replay_blocked", reason)
        if reason == "A different job already owns this Run":
            return _job_refusal("run_reserved_for_job", reason)
        if reason == "Run has already committed solver work":
            return _job_refusal("solve_already_committed", reason)
        if reason == "Missing or changed solve grant":
            return _job_refusal("permission_denied", reason)
        raise
    return {"status": "ok", "job": job}


def _dispatch_solve(server, name, args, store):
    if name == "cfd_transaction":
        return _handle_cfd_transaction(server, args, store)

    if name == "solve_monitor":
        if args.get("run_dir") and store is None:
            return {"status": "error", "error_code": "run_not_found"}
        observation = terminal_observation(store) if store else None
        if observation and observation.get("stages") and "initial_iteration" not in observation["stages"][0] and observation["stages"][0].get("mode") != "transient":
            spec = store.verify_spec_snapshot_integrity()["spec"]
            for index, (stage, config) in enumerate(zip(observation["stages"], spec["execution"]["stages"], strict=True)):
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
        out = {
            "last_committed": observation,
            "solve_job": job,
            "diagnosis": diagnosis,
            "status": "ok",
            "connected": server.backend.connected,
            "state": server.backend.read_state() if server.backend.connected else None,
        }
        if store:
            frozen = store.verify_spec_snapshot_integrity()
            spec = frozen.get("spec") if frozen["ok"] and frozen.get("anchored") else None
            if spec and spec.get("execution"):
                out["convergence_plan"] = convergence_plan(spec)
            transient = transient_summary(store, job, stages, spec)
            if transient is not None:
                out["transient"] = transient
        return out

    if name == "solve_control":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        action = str(args.get("action", "")).strip().lower()
        job = store.get_kv("solve_job")
        if action == "interrupt" and job:
            # Stop intent only. The owning lease, not this client, controls the solver.
            return _transition_job(store, job["job_id"], action)
        owned_stop = action == "interrupt" and server.backend.connected and server._bound_run_dir == store.run_dir
        denied = server._require_authorized_write(
            store,
            required_action="solve",
            tool_name="solve_control",
            require_grant=not owned_stop,
            block_when_interrupted=(
                action != "interrupt"
                and not (
                    action in {"pause", "resume"}
                    and job and job.get("worker") and job["state"] in {"running", "paused"}
                    and all(t["status"] == "pending" for t in store.has_unresolved_transactions())
                )
            ),
        )
        if denied is not None:
            return denied
        if action in {"pause", "resume"}:
            if not job:
                return _job_refusal("job_required", f"{action} requires an existing solve Job.")
            return _transition_job(store, job["job_id"], action)
        if action in {"submit", "retry"}:
            if server.backend.backend_status != "available" or server.backend.connected:
                return dict(status="error", error_code="idle_live_backend_required",
                            message=f"{action} requires an available, disconnected live backend.",
                            next_step="Use an idle live backend without calling connect. Do not interrupt other work.")
            frozen = store.verify_spec_snapshot_integrity().get("spec") or {}
            if frozen.get("schema_version") != 4 or not frozen.get("execution"):
                return {"status": "error", "error_code": "unsupported_route",
                        "message": "solve submit requires an executable solve route."}
            for required in required_solve_actions(frozen, delivery=True):
                denied = server._require_authorized_write(store, required_action=required, tool_name=name)
                if denied:
                    return denied
            if action == "retry" and not job:
                return _job_refusal("job_required", "retry requires a blocked solve Job.")
            from .fluent242 import Fluent242Adapter
            adapter = Fluent242Adapter(server.backend, store, api_tree=getattr(server.backend, "api_tree", None))
            preview = adapter.transaction({"solve_spec": True}, job_probe=partial(capability_matrix, DEFAULT_PROFILE))
            bound = adapter.binding
            grant = store.get_active_grant()
            if not grant:
                return {"status": "error", "error_code": "permission_denied"}
            digest = preview['preview_sha256']
            bound.verify()
            job_key = (
                job["job_id"]
                if job and (action == "retry" or job["preview_sha256"] == digest)
                else "job-" + digest[:20]
            )
            return _transition_job(store, job_key, action, grant_id=grant['grant_id'], preview_sha256=digest,
                                   qualification_required='qualification_grant' in preview['context'],
                                   binding_check=bound.recheck)
        if action != "interrupt" and store.get_kv("solve_job"):
            return _job_refusal("run_reserved_for_job", "The solve Job owns this Run.")
        if action in {"save_reload", "initialize", "hybrid_initialize", "standard_initialize"}:
            method = "standard" if action == "standard_initialize" else "hybrid"
            patch = {"save_reload": True} if action == "save_reload" else {"initialize": method}
            preview = _handle_cfd_transaction(server, {"dry_run": True, "patch": patch}, store)
            if preview.get("status") == "preview":
                preview["next_step"] = (
                    "For a permitted direct write, connect with this run_dir, then submit patch and "
                    "preview_sha256 to cfd_transaction with an idempotency_key."
                )
            return preview
        if action == 'checkpoint':
            if not server.backend.connected:
                return _not_connected()
            grant = store.get_active_grant()
            if not grant:
                raise RunStoreError('permission_denied')
            store.require_external_clear(continuing=True)
            if not store.get_kv("spec_snapshot_sha256"):
                store.require_task_not_stopped({})
            store.verify_execution_interval(grant['grant_id'], ['solve'], worker=server.worker_id)
            label = f'manual-{secrets.token_hex(4)}'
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
            if not owned_stop:
                return dict(status="error", error_code="no_owned_session",
                            message="No owned solver or Job to interrupt for this Run.",
                            next_step="Check solve_monitor and use the owning session. Do not start a new session.")
            if not (hasattr(server.backend, "interrupt") and callable(server.backend.interrupt)):
                return {"status": "error", "error_code": "action_unsupported", "message": "Backend does not support interrupt."}
            if store.task_identity():
                store.revoke_active_grant(reason='operator_interrupt', stop_scope='point' if store.task_identity()['point_id'] else 'task')
            res = server.backend.interrupt()
            store.append_event(
                phase="execute", action="solve_control:interrupt", target="backend", mutating=True, status="ok", detail=res
            )
            return {"status": "ok", **res}
        return {"status": "error", "error_code": "invalid_action", "message": f"Unsupported action: {action}"}

    if name == "recovery_diagnose":
        if args.get("run_dir") and store is None:
            return {"status": "error", "error_code": "run_not_found"}
        from omp_platform.recovery import build_recovery_trajectory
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
        unresolved = advice["next_step"] in {"monitor_pending", "reconcile_out_of_band"}
        if sm.halted and not unresolved:
            advice["next_step"] = "halt"
        if configured and dec.action == "apply_single_variable_recovery":
            advice["frozen_worker_step"] = configured
        review = dec.action == "reject_multi_variable_change" and "proposed_changes" not in args and not configured
        blocked = None
        if unresolved:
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
                trajectory=build_recovery_trajectory(target_store),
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
            "trajectory": build_recovery_trajectory(target_store),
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
        if store.is_read_only():
            return {
                "status": "error",
                "error_code": "permission_denied",
                "message": "The current read-only lock does not allow recover_tx.",
            }
        grant = store.get_active_grant()
        if grant is not None and "recover" not in grant["allow_actions"]:
            return {
                "status": "error",
                "error_code": "permission_denied",
                "message": "The current execution scope allowing 'recover' does not allow recover_tx.",
            }
        try:
            res = store.recover_transaction(
                tx_id=args["tx_id"],
                resolution=args["resolution"],
                operator=args["operator"],
                approval_method="autonomous-reconcile",
            )
        except RunStoreError as exc:
            return {
                "status": "error",
                "error_code": "recover_tx_rejected",
                "message": str(exc),
            }
        return {
            "status": "ok",
            "tx_status": res["status"],
            "transaction": res,
            **{k: v for k, v in res.items() if k != "status"},
        }

    return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled solve tool: {name}"}
