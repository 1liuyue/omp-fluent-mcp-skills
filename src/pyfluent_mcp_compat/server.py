"""29-tool layered, stable-surface MCP server with official `mcp` SDK stdio binding."""
from __future__ import annotations

import inspect
import json
import os
import secrets
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any, Sequence

from omp_platform.convergence.diagnostics import monitor_diagnosis
from omp_platform.geometry import audit_step_file, clean_step_non_ascii
from omp_platform.memory import MemoryError, distill_candidate, resolve_default_memory_root
from omp_platform.memory.context import open_memory
from omp_platform.memory.history import summary_receipt, validate_decisions
from omp_platform.memory.incidents import frozen_step, incident_advice
from omp_platform.memory.learning import learn_on_delivery
from omp_platform.memory.orchestrator import STAGES, recommend
from omp_platform.meshing import audit_mesh_h5, evaluate_mesh_quality
from omp_platform.physics import (
    audit_yplus,
    compare_field_coverage,
    compute_gci,
    operating_scales,
)
from omp_platform.post import build_offline_report, finite_stats, sample_vector_rows
from omp_platform.post.solve_evidence import audit_run_flux, terminal_observation
from omp_platform.project import ArtifactView, CleanupError, ProjectError, cleanup_run
from omp_platform.project.manager import init_run_at_path, verify_live_project
from omp_platform.recovery import RecoveryStateMachine
from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.tx import (
    SagaError,
    SagaExecutor,
    compile_transaction_plan,
    reconcile_post_solve,
)
from omp_platform.tx.simulation_spec import SimulationSpec
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from omp_platform.viz import audit_figure_manifest, check_image_content, render_figure_contract

from .backends import (
    BackendUnavailableError,
    FluentBackendProtocol,
    create_backend,
    resolve_backend_mode,
)
from .backends.steady import stage_result
from .catalog import TOOL_CATALOG
from .layers import check_layer_access, validate_layer_name
from .profile import DEFAULT_PROFILE, capability_matrix, profile_status
from .skills_ext import build_skills_extensions

class OmpMcpServer:
    """Session-isolated, stable-surface 29-tool MCP dispatcher."""

    def __init__(
        self,
        *,
        session_id: str | None = None,
        backend: FluentBackendProtocol | None = None,
        backend_mode: str | None = None,
        work_dir: str | Path | None = None,
        allowed_roots: Sequence[str | Path] | None = None,
        memory_root: str | Path | None = None,
    ) -> None:
        self.session_id = session_id or f"stdio-{os.getpid()}-{secrets.token_hex(4)}"
        resolved_work_dir = work_dir if work_dir is not None else (os.environ.get("OMP_FLUENT_WORKDIR") or None)
        if backend is not None:
            self.backend: FluentBackendProtocol = backend
            self.backend_mode = "injected"
        else:
            self.backend_mode = resolve_backend_mode(backend_mode)
            self.backend = create_backend(self.backend_mode, work_dir=resolved_work_dir)
        self.allowed_roots = list(allowed_roots) if allowed_roots is not None else None
        self.memory_root = Path(memory_root).resolve() if memory_root else resolve_default_memory_root()
        self._bound_run_dir: Path | None = None
        self._session_config: dict[str, Any] = {}
        self._call_lock = threading.RLock()
        self.worker_id: str | None = None

    def list_tools(self) -> list[dict[str, Any]]:
        """Return the stable 29-tool catalog with pure MCP ToolAnnotations."""
        return [
            {
                "name": spec.name,
                "description": f"[{spec.layer}/{spec.access}] {spec.description}",
                "inputSchema": spec.parameters,
                "annotations": {
                    "readOnlyHint": spec.read_only_hint,
                    "destructiveHint": spec.destructive_hint,
                },
            }
            for spec in TOOL_CATALOG
        ]

    def _confine(self, raw_path: str | Path, *, must_exist: bool = False) -> Path:
        if self.allowed_roots is not None:
            return resolve_confined_path(str(raw_path), self.allowed_roots, must_exist=must_exist)
        return Path(raw_path).resolve()

    @staticmethod
    def _require_authorized_write(
        store: RunStore,
        *,
        required_action: str | None = None,
        tool_name: str,
        require_grant: bool = True,
        block_when_interrupted: bool = True,
    ) -> dict[str, Any] | None:
        """Centralized authorization and unknown-interrupted write-freeze gate for mutating tools."""
        if require_grant:
            grant = store.get_active_grant()
            if (
                grant is None
                or grant["scope"] == "read-only"
                or (required_action is not None and required_action not in grant["allow_actions"])
                or (required_action == 'udf' and grant.get('approval_method') not in {'oob-tty', 'oob-hmac-token'})
            ):
                action_hint = f" allowing '{required_action}'" if required_action else ""
                return {
                    "status": "error",
                    "error_code": "permission_denied",
                    "message": (
                        f"Active out-of-band Permission Grant{action_hint} is required for {tool_name}."
                    ),
                }
        if block_when_interrupted:
            unresolved = store.has_unresolved_transactions()
            if unresolved:
                ids = [f"{t['tx_id']}({t['status']})" for t in unresolved]
                return {
                    "status": "error",
                    "error_code": "writes_frozen_interrupted",
                    "message": (
                        f"{tool_name} is blocked while unresolved transaction(s) exist: {', '.join(ids)}. "
                        "Run out-of-band `omp-fluent recover-tx` first."
                    ),
                    "unresolved_transactions": unresolved,
                }
        return None

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._call_lock:
            return self._call_tool_locked(name, arguments)

    def _call_tool_locked(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = dict(arguments or {})
        run_dir = args.get("run_dir")
        if run_dir is not None and self.allowed_roots is not None:
            try:
                run_dir = str(resolve_confined_path(str(run_dir), self.allowed_roots, must_exist=False))
                args["run_dir"] = run_dir
            except PathSecurityError as exc:
                return {"status": "error", "error_code": "path_security_error", "message": str(exc)}

        store: RunStore | None = None
        if run_dir and name != "create_run":
            candidate = RunStore(run_dir)
            if candidate.db_path.is_file():
                store = candidate

        blocked = check_layer_access(tool_name=name, session_id=self.session_id, store=store)
        if blocked is not None:
            return blocked

        try:
            if (self.backend.connected and self._bound_run_dir is not None and run_dir
                    and name in {"cfd_transaction", "solve_monitor", "solve_control", "switch_to_solver"}
                    and Path(run_dir).resolve() != self._bound_run_dir):
                return {"status": "error", "error_code": "session_bound_to_other_run"}
            if (store is not None and (self.backend.backend_status != 'simulated' or store.run_dir.parent.name == 'runs')
                    and (name in {"switch_to_solver", "cfd_transaction"}
                         or (name == "solve_control" and args.get("action") != "interrupt"))):
                if store.run_dir.parent.name == "runs":
                    self._confine(store.run_dir.parent.parent, must_exist=True)
                if name != "cfd_transaction":
                    integrity = store.verify_spec_snapshot_integrity()
                    verify_live_project(store, integrity)
                    frozen = integrity.get('spec') or {}
                    if frozen.get('schema_version') == 3 and not (
                            frozen.get('execution') == 'regional_solve' and name == 'solve_control'
                            and args.get('action') in ('submit', 'retry', 'pause', 'resume')):
                        return dict(status='error', error_code='unsupported_route', message='Regional controls require a frozen worker schedule')
                if self.backend.backend_status != 'simulated' and self.backend.connected and self._bound_run_dir != store.run_dir:
                    return {"status": "error", "error_code": "session_bound_to_other_run",
                            "message": "Connect with the target run_dir before live operations."}
            response = self._dispatch(name, args, store)
        except BackendUnavailableError as exc:
            response = {"status": "unavailable", "error_code": exc.code, "message": str(exc)}
        except SagaError as exc:
            response = {"status": "error", "error_code": exc.code, "message": str(exc)}
        except ProjectError as exc:
            return exc.as_dict()
        except (CleanupError, MemoryError) as exc:
            return {"status": "error", "error_code": exc.code, "message": str(exc)}
        except PathSecurityError as exc:
            return {"status": "error", "error_code": "path_security_error", "message": str(exc)}
        except (RunStoreError, FileNotFoundError, KeyError, ValueError, RuntimeError) as exc:
            response = {"status": "error", "error_code": "tool_error", "message": str(exc)}
        if name in {"cfd_transaction", "solve_control", "solve_monitor", "connect", "figure_render", "field_extract"}:
            failed = response.get("status") in {"rolled_back", "blocked", "unknown-interrupted", "error", "unavailable"}
            if failed:
                stage = {"figure_render": "L5", "field_extract": "L4"}.get(name, "L3")
                if name == "cfd_transaction" and isinstance(args.get("patch"), dict) and (
                        args["patch"].keys() & {"build_mesh", "register_boundary_areas"}):
                    stage = "L2"
                response["memory"] = incident_advice(
                    store, str(response.get("error") or response.get("message") or response.get("reason") or ""),
                    stage=stage, error_code=str(response.get("error_code") or ""),
                    root=self.memory_root, allowed_roots=self.allowed_roots)
            if (store and name == "cfd_transaction" and response.get("tx_id") and not response.get("duplicate")
                    and response.get("status") in {"rolled_back", "committed"}):
                recovery = args.get("patch", {}).get("recovery")
                if failed or recovery:
                    if recovery and not failed:
                        response["memory"] = incident_advice(store, recovery["symptom"], root=self.memory_root,
                                                             allowed_roots=self.allowed_roots)
                    receipt = summary_receipt(response["memory"])
                    receipt["tx_id"] = response["tx_id"]
                    try:
                        store.append_event(phase="solve" if receipt["stage"] == "L3" else "mesh",
                                           action="memory_incident" if failed else "memory_recovery",
                                           target=response["tx_id"], mutating=False,
                                           status=response["status"], detail=receipt)
                    except (OSError, sqlite3.Error, RunStoreError):
                        response["memory"]["receipt_status"] = "unavailable"
        return response

    def _recommend(self, layer: str, store: RunStore | None = None) -> dict[str, Any]:
        stage = STAGES[layer]
        try:
            context = open_memory(self.memory_root, run=store, allowed_roots=self.allowed_roots)
            return recommend(context, stage)
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError, sqlite3.Error) as exc:
            # Advisory failure must neither change a committed operation's result nor leak private YAML.
            return dict(status="unavailable", stage=stage, items=[], advisory_only=True,
                        error_code=getattr(exc, "code", "memory_context_unavailable"))

    def _dispatch(self, name: str, args: dict[str, Any], store: RunStore | None) -> dict[str, Any]:
        # --- L0: env ---
        if name == "env_probe":
            lock_arg = args.get("profile_lock_path")
            safe_lock = self._confine(lock_arg, must_exist=False) if lock_arg else None
            prof = profile_status(safe_lock) if safe_lock is not None else None
            return {
                "status": "ok",
                "session_id": self.session_id,
                "python": sys.version.split()[0],
                "backend_connected": self.backend.connected,
                "backend_name": getattr(self.backend, "backend_name", "unknown"),
                "backend_status": getattr(self.backend, "backend_status", "unknown"),
                "backend_mode": self.backend_mode,
                "tool_count": len(TOOL_CATALOG),
                "profile": prof,
                "memory": self._recommend("env"),
            }

        if name == "memory_query":
            if "run_dir" in args and store is None:
                return {"status": "error", "error_code": "run_not_found"}
            project = self._confine(args["project_dir"], must_exist=True) if "project_dir" in args else None
            try:
                context = open_memory(self.memory_root, run=store, project_dir=project,
                                      allowed_roots=self.allowed_roots)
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
                    stage = STAGES.get(store.get_session_layer(self.session_id))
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
            target = self._confine(args["run_dir"])
            if target.parent.name == "runs":
                self._confine(target.parent.parent, must_exist=True)
            result = init_run_at_path(
                target, decision=str(args.get("decision", "unspecified")), run_id=args.get("run_id"),
                from_parent=args.get("parent_run_id"), parent_checkpoint_sha256=args.get("parent_checkpoint_sha256"),
            )
            created = RunStore(target)
            result["memory"] = self._recommend("frame", created)
            created.append_event(phase="frame", action="memory_recommend", target="create_run", mutating=False,
                                 status=result["memory"]["status"], detail=summary_receipt(result["memory"]))
            return result

        if name == "run_status":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            return {
                "status": "ok",
                "session_id": self.session_id,
                "active_layer": store.get_session_layer(self.session_id),
                "run_meta": store.get_run_meta(flush_projections=False),
                "active_grant": store.get_active_grant(),
                "solve_job": store.get_kv('solve_job'),
                "gates": store.list_gates(),
                "transactions": store.list_transactions(),
                "artifacts": store.list_artifacts(),
            }

        if name == "case_inspect":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            view = ArtifactView(store.run_dir)
            return dict(status='ok', **view.inspect(verify_hashes=bool(args.get('verify_hashes', False))))

        if name == "api_discover":
            q = str(args.get("query", "")).strip().lower()
            if args.get("path") == "simulation_spec":
                return {"status": "ok", "source": "simulation_spec", "schema": SimulationSpec.model_json_schema()}
            if args.get('path') == 'simulation_spec.v3':
                from omp_platform.tx.regional_spec import RegionalSpec
                return dict(status='ok', source='simulation_spec.v3', route='spec_only',
                            opt_in_routes=['regional_setup', 'regional_solve'], schema=RegionalSpec.model_json_schema())
            path = args.get('path') or ''
            if (path == 'settings' or path.startswith('settings.')) and not args.get('capabilities'):
                from .settings_schema import discover_settings
                if args.get('mode', 'solver') != 'solver':
                    return dict(status='unavailable', reason='solver_schema_only')
                return discover_settings(path, q)
            if args.get("capabilities") or args.get("path"):
                matrix = capability_matrix(DEFAULT_PROFILE,
                    dimension=args.get("dimension", self._session_config.get("dimension", 3)),
                    mode=args.get("mode", "solver"), backend_status=self.backend.backend_status)
                term = str(args.get("path") or q).lower()
                matrix["operations"] = [row for row in matrix["operations"]
                                        if term in row["operation"] or term in row["path"]]
                if not term or 'regional' in term or any(row['operation']=='regional_setup' for row in matrix['operations']):
                    from .regional_qualification import regional_matrix
                    matrix['regional_qualifications'] = regional_matrix(DEFAULT_PROFILE, dimension=matrix['dimension'],
                        mode=matrix['mode'], backend_status=self.backend.backend_status, allowed_roots=self.allowed_roots)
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
                return {"status": "ok", **store.set_session_layer(self.session_id, layer)}
            memory = self._recommend(layer, store)
            receipt = summary_receipt(memory)
            phase = store.set_session_layer(self.session_id, layer, memory=receipt)
            return {"status": "ok", **phase, "memory": memory}

        if name == "grant_manage":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            action = str(args.get("action", "propose")).strip().lower()
            if action == "propose":
                res = store.propose_grant(
                    scope=str(args.get("scope", "write-approved")),
                    allow_actions=args.get("allow_actions"),
                    proposed_by=f"mcp:{self.session_id}",
                )
                return {"status": "ok", **res}
            if action == "revoke":
                res = store.revoke_active_grant(reason=str(args.get("reason", "mcp_revoke")))
                return {"status": "ok", **res}
            return {
                "status": "error",
                "error_code": "self_approval_forbidden",
                "message": "MCP cannot activate grants; use out-of-band `omp-fluent grant approve`.",
            }

        if name == "connect":
            req_run = self._confine(args["run_dir"], must_exist=False) if args.get("run_dir") else None
            if self.backend.connected and self._bound_run_dir is not None and req_run is not None and req_run != self._bound_run_dir:
                return {
                    "status": "error",
                    "error_code": "session_bound_to_other_run",
                    "message": f"Backend session is bound to {self._bound_run_dir}; disconnect before connecting to {req_run}.",
                }
            spec = {}
            if self.backend.backend_status == "available" and store is None:
                return {"status": "error", "error_code": "run_required"}
            if store is not None:
                job = store.get_kv('solve_job')
                if job and (job['state'] != 'running' or job.get('worker') != self.worker_id):
                    return {'status': 'error', 'error_code': 'run_reserved_for_job'}
                if job:
                    grant = store.get_active_grant()
                    if not grant or job['grant_id'] != grant['grant_id']:
                        return {'status': 'error', 'error_code': 'permission_denied'}
                integrity = store.verify_spec_snapshot_integrity()
                if self.backend.backend_status == "available" or store.run_dir.parent.name == "runs":
                    self._confine(store.run_dir.parent.parent, must_exist=True)
                    verify_live_project(store, integrity)
                spec = integrity.get("spec") or {}
            if spec.get('schema_version') == 3:
                if spec.get('execution') == 'regional_solve' and not self.worker_id:
                    return dict(status='error', error_code='regional_worker_required')
                for action in (('solve', 'qualify', 'udf') if 'udf' in spec else ('solve', 'qualify')):
                    denied = self._require_authorized_write(store, required_action=action, tool_name=name)
                    if denied:
                        return denied
                if self.backend.backend_status != 'available':
                    return dict(status='unavailable', error_code='live_solver_required')
                if not self.backend.connected:
                    from omp_platform.jobs.supervision import check_budget
                    check_budget(store.run_dir, spec['resource_limits'], 0, admission=True)
            source = spec.get("source", {})
            dim = args.get("dimension", self._session_config.get("dimension", source.get("dimension", 3)))
            cores = args.get("cores", self._session_config.get("cores", 1))
            if (type(dim) is not int or dim not in (2, 3) or dim != source.get("dimension", dim)
                    or type(cores) is not int or cores < 1 or args.get("mode", "solver") != "solver"
                    or cores > spec.get("resource_limits", {}).get("max_cores", cores)):
                return {"status": "error", "error_code": "invalid_session_config"}
            config = {"dimension": dim, "cores": cores, "mode": "solver"}
            if self.backend.connected and config != self._session_config:
                return {"status": "error", "error_code": "session_config_mismatch"}
            res = self.backend.connect(dimension=dim, processor_count=cores, work_dir=req_run)
            if req_run is not None:
                self._bound_run_dir = req_run
            self._session_config = config
            return {"status": "ok", **res, **config, "bound_run_dir": str(self._bound_run_dir) if self._bound_run_dir else None}

        if name == "disconnect":
            res = self.backend.disconnect()
            self._bound_run_dir = None
            self._session_config = {}
            return {"status": "ok", **res}

        # --- L2: mesh ---
        if name == "geometry_audit":
            safe_step = self._confine(args["step_path"], must_exist=True)
            return {"status": "ok", **audit_step_file(safe_step)}

        if name == "geometry_prepare":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            denied = self._require_authorized_write(
                store,
                required_action="mesh",
                tool_name="geometry_prepare",
                require_grant=bool(store.get_kv("spec_snapshot_sha256")),
                block_when_interrupted=True,
            )
            if denied is not None:
                return denied
            safe_src = self._confine(args["step_path"], must_exist=True)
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
            if args.get('profile') == 'low_re_feedback':
                from omp_platform.meshing.feedback import wall_feedback
                if not store:
                    return {'status':'error','error_code':'run_not_found'}
                return {**wall_feedback(store), 'persisted':False}
            metric_keys = ('min_cell_volume', 'min_orthogonal_quality', 'max_skewness', 'max_aspect_ratio')
            metrics = {k: args[k] for k in metric_keys if k in args}
            if args.get('run_dir') and not args.get('h5_path') and not metrics:
                from omp_platform.meshing.binding import audit_mesh_receipt
                if not store:
                    return {'status': 'error', 'error_code': 'run_not_found'}
                integrity = store.verify_spec_snapshot_integrity()
                if not integrity['ok']:
                    return {'status': 'error', 'error_code': integrity['error_code'], 'message': integrity['reason']}
                spec = integrity.get('spec') or {}
                if spec.get('mesh'):
                    self._confine(store.run_dir.parent.parent, must_exist=True)
                    verify_live_project(store, integrity)
                    if args.get('profile') and args['profile'] != spec['mesh']['profile']:
                        return {'status': 'error', 'error_code': 'mesh_profile_mismatch'}
                return dict(status='ok', persisted=False, handoff=audit_mesh_receipt(store, spec))
            result['handoff'] = dict(verdict=Verdict.UNKNOWN.value, reason='committed_mesh_receipt_required')
            if args.get("h5_path"):
                safe_h5 = self._confine(args["h5_path"], must_exist=True)
                result["h5_audit"] = audit_mesh_h5(safe_h5, declared_unit=args.get("declared_unit"))
                if args.get('profile') and args.get('declared_unit')=='m':
                    from omp_platform.meshing import measured_mesh_quality
                    result['measured'] = measured_mesh_quality(safe_h5,profile=args['profile'])
            if metrics or not args.get('h5_path'):
                audit = evaluate_mesh_quality(metrics, profile=str(args.get('profile', 'internal-steady-rans')))
                audit['evidence_source'] = 'caller_supplied'
                audit['threshold_verdict'] = audit['overall_verdict']
                if audit['overall_verdict'] == MECHANICAL_MAX_VERDICT.value:
                    audit['overall_verdict'] = Verdict.UNKNOWN.value
                result['quality_audit'] = audit
            result["persisted"] = False
            return result

        if name == "switch_to_solver":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            denied = self._require_authorized_write(
                store,
                tool_name="switch_to_solver",
                required_action="mesh",
                block_when_interrupted=True,
            )
            if denied is not None:
                return denied
            if not self.backend.connected:
                return {"status": "error", "error_code": "not_connected", "message": "Backend is not connected."}
            backend_res: dict[str, Any] = {"mode": "solver", "switched": False}
            if hasattr(self.backend, "switch_to_solver") and callable(self.backend.switch_to_solver):
                backend_res = self.backend.switch_to_solver()
            store.set_kv("solver_mode", str(backend_res.get("mode", "solver")))
            store.append_event(
                phase="baseline",
                action="switch_to_solver",
                target="backend",
                mutating=True,
                status="ok",
                detail={"session_id": self.session_id, **backend_res},
            )
            return {"status": "ok", **backend_res, "session_id": self.session_id}

        # --- L3: solve ---
        if name == "cfd_transaction":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            executor = SagaExecutor(store, self.backend)
            layer = store.get_session_layer(self.session_id)
            patch_scope = str(args.get("patch_scope", layer)).strip().lower()
            patch = args.get("patch")
            if not isinstance(patch, dict):
                return {"status": "error", "error_code": "invalid_patch", "message": "patch must be an object"}
            required_layer = 'mesh' if patch.keys() & {'build_mesh','register_boundary_areas'} else 'solve'
            if layer != required_layer or patch_scope != required_layer:
                return {
                    "status": "error",
                    "error_code": "layer_blocked",
                    "message": f"Operation requires {required_layer} layer and matching patch_scope.",
                    "session_id": self.session_id,
                    "active_layer": layer,
                    "suggested_layer": required_layer,
                }
            integrity = store.verify_spec_snapshot_integrity()
            if not integrity["ok"]:
                return {
                    "status": "error", "error_code": integrity["error_code"], "message": integrity["reason"],
                    "spec_integrity": {k: v for k, v in integrity.items() if k != "spec"},
                }
            if self.backend.backend_status != "simulated" or store.run_dir.parent.name == "runs":
                verify_live_project(store, integrity)

            spec = integrity.get("spec") or {}
            if store.get_kv('study'):
                return {'status':'error', 'error_code':'study_control_not_executable'}
            if 'study_point' in spec:
                from omp_platform.study import validate_binding
                from omp_platform.adaptive import require_candidate
                control, definition = validate_binding(store, spec['study_point'])
                require_candidate(control, definition, spec['study_point'], layer)
                if (layer=='solve' and 'iteration_window' in spec['study_point']
                        and not args.get('dry_run', False) and not self.worker_id):
                    raise ValueError('study_requires_segmented_worker')
                if patch not in ({'build_mesh':True}, {'solve_spec':True}):
                    return {'status':'error', 'error_code':'immutable_design_point'}
            regional = spec.get('schema_version') == 3
            if regional:
                key = 'solve_spec' if spec.get('execution') == 'regional_solve' else 'regional_setup'
                if patch.keys() != {key} or patch[key] is not True or args.get('expected_readback'):
                    return dict(status='error', error_code='unsupported_route', message=f'Use only {key}: true')
                if args.get('boundary_areas') is not None:
                    return dict(status='error', error_code='invalid_patch', message='Regional areas are mesh-bound')
                if not args.get('dry_run'):
                    for action in (('solve', 'qualify', 'udf') if 'udf' in spec else ('solve', 'qualify')):
                        denied = self._require_authorized_write(store, required_action=action, tool_name=name)
                        if denied:
                            return denied
                    if self.backend.backend_status != 'available' or not self.backend.connected:
                        return dict(status='unavailable', error_code='connected_live_solver_required')
            source_path = None
            if regional or patch.keys() & {'load_source','solve_spec','build_mesh'}:
                if (spec.get("schema_version") not in (2, 3) or store.run_dir.parent.name != "runs"
                        or not integrity.get("input_manifest_sha256")):
                    return {"status": "error", "error_code": "source_not_registered"}
                source = spec["source"]
                project = self._confine(store.run_dir.parent.parent, must_exist=True)
                source_path = resolve_confined_path(project / source["rel_path"], [project / "inputs"], must_exist=True)
                warm = spec.get('study_point', {}).get('parent_id')
                if warm and layer == 'mesh':
                    raise ValueError('warm point cannot remesh')
                if warm:
                    from omp_platform.study import warm_source
                    source_path, source = warm_source(store, spec)
                    spec = dict(spec, source=source)
                elif 'mesh' in spec and layer=='solve':
                    from omp_platform.meshing.binding import selected_mesh
                    source_path,source = selected_mesh(store,spec)
                    spec = dict(spec,source=source)
                if source['kind'] == 'case_data' and not warm:
                    from omp_platform.post.cff_pair import validate_pair
                    data = resolve_confined_path(project / source['data_rel_path'], [project / 'inputs'], must_exist=True)
                    try:
                        validate_pair(source_path, data, spec)
                    except (ValueError, OSError, KeyError, IndexError) as exc:
                        return {'status': 'error', 'error_code': 'restart_mismatch', 'message': str(exc)}
                if self._session_config and self._session_config["dimension"] != source["dimension"]:
                    return {"status": "error", "error_code": "invalid_session_config"}
            areas = args.get("boundary_areas")
            cached = store.get_boundary_areas()
            if layer == "solve" and cached and areas is not None and areas != cached:
                return {"status": "error", "error_code": "boundary_area_conflict"}
            try:
                compiled_plan = compile_transaction_plan(
                    spec, patch, registered_source=str(source_path) if source_path else None,
                    boundary_areas=cached if layer == "solve" and areas is None else areas,
                    strict_missing_areas=True,
                )
            except ValueError as exc:
                return {"status": "error", "error_code": "invalid_patch", "message": str(exc)}
            if 'build_mesh' in patch:
                if self.backend.connected or self.backend.backend_status != 'available':
                    return {'status':'unavailable','error_code':'fresh_pyfluent_backend_required'}
                host = capability_matrix(DEFAULT_PROFILE,dimension=3,mode='meshing',backend_status='available')
                if host['profile_status'] not in ('matched_receipts','sp0_revalidation_required'):
                    return {'status':'unavailable','error_code':host['profile_status']}
                compiled_plan.context['host'] = {k:host[k] for k in ('build_id','product_version','profile_sha256','pyfluent_version')}
                from omp_platform.meshing.binding import prior_budget_failure, sizing_advice
                prior = prior_budget_failure(store, integrity['snapshot_file_sha256'], host['profile_sha256'])
                if prior:
                    return dict(status='error', error_code='spec_precheck_blocked',
                                message='Final mesh exceeded max_cells. Revise sizing or budget in a new Run.',
                                spec_precheck=dict(overall_verdict=Verdict.BLOCKED.value, checks=[prior],
                                                   repairs=['create_new_run_with_revised_mesh_budget_or_sizing']))
                if spec['source']['kind']=='step':
                    import shutil
                    from importlib.util import find_spec
                    from omp_fluent_mcp.config import load_config
                    from omp_platform.meshing.binding import cad_binding
                    executable=load_config().freecad_exe or shutil.which('freecadcmd')
                    if not executable or not Path(executable).is_file():
                        return {'status':'unavailable','error_code':'freecadcmd_not_found'}
                    if spec['mesh']['method']=='gmsh-hxt-bl-poly' and find_spec('gmsh') is None:
                        return {'status':'unavailable','error_code':'gmsh_not_installed'}
                    params = compiled_plan.ops[0].params
                    params['cad'] = cad_binding(source_path, spec, executable)
                    compiled_plan.precheck['mesh_sizing'] = sizing_advice(params['cad'], params['recipe'], params['kinds'])
            pre = compiled_plan.precheck
            if pre["overall_verdict"] in {Verdict.BLOCKED.value, Verdict.UNKNOWN.value}:
                return {
                    "status": "error", "error_code": "spec_precheck_blocked",
                    "message": "Patch violates frozen specification or lacks required evidence.",
                    "spec_precheck": pre,
                }
            if args.get("simulate_crash_after_apply") and self.backend.backend_status != "simulated":
                return {"status": "error", "error_code": "fault_injection_forbidden"}
            if layer == "solve" and self.backend.backend_status != "simulated":
                matrix = capability_matrix(DEFAULT_PROFILE, dimension=self._session_config.get("dimension",
                    spec.get("source", {}).get("dimension", 3)), mode="solver", backend_status=self.backend.backend_status)
                session = self._session_config or {'dimension': matrix['dimension'], 'mode': 'solver', 'cores': 1}
                compiled_plan.context.update({"capabilities": matrix, "session": session})
                verified = {row["operation"] for row in matrix["operations"] if row["available"]}
                missing = sorted({op.op_type for op in compiled_plan.ops} - verified)
                adjustment = next(row['values'] for row in matrix['operations'] if row['operation']=='set_relaxation')
                allowed = {}
                if (isinstance(adjustment, dict) and isinstance(adjustment.get('parameters'), dict)
                        and adjustment['coupling'] == (spec.get('solution') or {}).get('coupling')):
                    allowed = adjustment['parameters']
                for op in compiled_plan.ops:
                    if op.op_type == 'set_relaxation' and allowed.get(op.params['name']) != op.params['value']:
                        missing = sorted(set(missing) | {'set_relaxation'})
                    for step in op.params.get('monitor', {}).get('recovery', []):
                        active = store.get_active_grant()
                        if not step.items() <= allowed.items() or not active or 'recover' not in active['allow_actions']:
                            return {'status':'error', 'error_code':'verified_recovery_grant_required'}
                if regional:
                    if (matrix['profile_status'] not in {'matched_receipts', 'sp0_revalidation_required'}
                            or any(row['state'] == 'unavailable' for row in matrix['operations']
                                   if row['operation'] in missing)):
                        return dict(status='unavailable', error_code='operation_not_verified', reason=matrix['profile_status'])
                    actions = ['solve', 'qualify']
                    if 'udf' in spec:
                        actions.append('udf')
                    compiled_plan.context.update(regional_setup=True, required_actions=actions,
                                                 unverified_operations=missing)
                elif missing:
                    active = store.get_active_grant()
                    qualification = (patch == {'solve_spec': True} and self.backend.backend_status == 'available'
                                     and matrix['profile_status'] in {'matched_receipts', 'sp0_revalidation_required'}
                                     and active and {'qualify', 'solve'} <= set(active['allow_actions'])
                                     and all(row['state'] != 'unavailable' for row in matrix['operations']
                                             if row['operation'] in missing))
                    if not qualification:
                        return {"status": "unavailable", "error_code": "operation_not_verified", "operations": missing,
                                "reason": matrix["profile_status"]}
                    compiled_plan.context['qualification_grant'] = active['grant_id']
            if 'solve_spec' in patch and self.backend.backend_status == 'simulated' and not args.get('dry_run'):
                return {'status': 'unavailable', 'error_code': 'live_solver_required'}
            expected = args.get("expected_readback")
            if args.get("dry_run", False):
                return executor.dry_run(layer=layer, plan=compiled_plan, expected_readback=expected)
            sim_crash = bool(args.get("simulate_crash_after_apply", False))
            return executor.execute(
                idempotency_key=str(args["idempotency_key"]),
                layer=layer,
                plan=compiled_plan,
                preview_sha256=str(args["preview_sha256"]),
                expected_readback=expected,
                simulate_crash_after_apply=sim_crash,
                worker=self.worker_id,
            )

        if name == "solve_monitor":
            if args.get('run_dir') and store is None:
                return {'status': 'error', 'error_code': 'run_not_found'}
            observation = terminal_observation(store) if store else None
            if observation and observation.get('stages') and 'initial_iteration' not in observation['stages'][0]:
                # Old receipts counted transcript rows, including the restart baseline. Preserve raw evidence.
                spec = store.verify_spec_snapshot_integrity()['spec']
                for index, (stage, config) in enumerate(zip(observation['stages'], spec['solution']['stages'], strict=True)):
                    path = resolve_confined_path(store.run_dir / 'solve' / f'stage-{index}.trn', [store.run_dir], must_exist=True)
                    actual = stage_result(path, config['iterations'])
                    if actual['last'] != stage['last'] or actual['stop'] != stage['stop']:
                        return {'status': 'error', 'error_code': 'stage_evidence_mismatch'}
                    stage.update(actual, count_source='transcript', transcript_sha256=sha256_file(path))
            job = store.get_kv('solve_job') if store else None
            stages = (observation or {}).get('stages') or []
            batches = stages[-1].get('batches', []) if stages else []
            if job and job.get('state') != 'completed':
                diagnosis = dict(monitor_diagnosis(job.get('latest'), job_state=job['state']), source='worker_sample')
            else:
                diagnosis = dict(monitor_diagnosis(batches[-1] if batches else None), source='last_committed')
            return {
                'last_committed': observation,
                'solve_job': job, 'diagnosis': diagnosis,
                "status": "ok",
                "connected": self.backend.connected,
                "state": self.backend.read_state() if self.backend.connected else None,
            }

        if name == "solve_control":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            action = str(args.get("action", "")).strip().lower()
            denied = self._require_authorized_write(
                store,
                required_action="solve",
                tool_name="solve_control",
                block_when_interrupted=(action != 'interrupt' and not (
                    action in {'pause', 'resume'} and (store.get_kv('solve_job') or {}).get('state') in {'running','paused'}
                    and all(t['status'] == 'pending' for t in store.has_unresolved_transactions()))),
            )
            if denied is not None:
                return denied
            job = store.get_kv('solve_job')
            if job and action in {'pause', 'resume', 'interrupt'}:
                return {'status': 'ok', 'job': store.transition_solve_job(job['job_id'], action)}
            if action in {'submit', 'retry'}:
                frozen = store.verify_spec_snapshot_integrity().get('spec') or {}
                if 'udf' in frozen:
                    denied = self._require_authorized_write(store, required_action='udf', tool_name=name)
                    if denied:
                        return denied
                if frozen.get('execution') == 'regional_solve':
                    denied = self._require_authorized_write(store, required_action='qualify', tool_name=name)
                    if denied:
                        return denied
                if action == 'submit' and frozen.get('figures'):
                    denied = self._require_authorized_write(store, required_action='deliver', tool_name=name)
                    if denied:
                        return denied
                if self.backend.backend_status != 'available' or self.backend.connected:
                    return {'status': 'error', 'error_code': 'idle_live_backend_required'}
                preview = self.call_tool('cfd_transaction', {'run_dir': str(store.run_dir), 'dry_run': True,
                                                            'patch': {'solve_spec': True}})
                if preview['status'] != 'preview':
                    return preview
                grant = store.get_active_grant()
                if not grant:
                    return {'status': 'error', 'error_code': 'permission_denied'}
                digest = preview['preview_sha256']
                job_key = job['job_id'] if job and (action == 'retry' or job['preview_sha256'] == digest) else 'job-' + digest[:20]
                job = store.transition_solve_job(job_key, action, grant_id=grant['grant_id'],
                                                  preview_sha256=digest)
                return {'status': 'ok', 'job': job}
            if action != 'interrupt' and store.get_kv('solve_job'):
                return {'status': 'error', 'error_code': 'run_reserved_for_job'}
            if action == "save_reload":
                cas, dat = self.backend.save_case_data(store.run_dir / "solve" / "final")
                reloaded = self.backend.reload_case_data(cas, dat)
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
                if not (hasattr(self.backend, "initialize") and callable(self.backend.initialize)):
                    return {"status": "error", "error_code": "action_unsupported", "message": "Backend does not support initialize."}
                res = self.backend.initialize(method=method)
                store.append_event(phase="execute", action=f"solve_control:{action}", target="backend", mutating=True, status="ok", detail=res)
                return {"status": "ok", **res}
            if action == "checkpoint":
                label = f"manual-{secrets.token_hex(4)}"
                ckpt_ref = self.backend.checkpoint(label)
                store.append_event(phase="execute", action="solve_control:checkpoint", target=ckpt_ref, mutating=True, status="ok", detail={"checkpoint_ref": ckpt_ref})
                return {"status": "ok", "checkpoint_ref": ckpt_ref}
            if action == "interrupt":
                if not (hasattr(self.backend, "interrupt") and callable(self.backend.interrupt)):
                    return {"status": "error", "error_code": "action_unsupported", "message": "Backend does not support interrupt."}
                res = self.backend.interrupt()
                store.append_event(phase="execute", action="solve_control:interrupt", target="backend", mutating=True, status="ok", detail=res)
                return {"status": "ok", **res}
            return {"status": "error", "error_code": "invalid_action", "message": f"Unsupported action: {action}"}

        if name == "recovery_diagnose":
            if "commit" in args:
                return {"status": "error", "error_code": "read_only_tool", "message": "Use cfd_transaction patch.recovery"}
            if args.get("run_dir") and store is None:
                return {"status": "error", "error_code": "run_not_found"}
            target_store = store
            if target_store is None and self._bound_run_dir is not None:
                bound_candidate = RunStore(self._bound_run_dir)
                if bound_candidate.db_path.is_file():
                    target_store = bound_candidate
            if target_store is not None:
                sm = RecoveryStateMachine.from_dict(target_store.get_recovery_state())
            else:
                sm = RecoveryStateMachine()
            symptom = str(args["symptom"])
            advice = incident_advice(target_store, symptom, root=self.memory_root, allowed_roots=self.allowed_roots)
            remaining = max(0, sm.config.max_attempts - sm.attempts)
            configured = None
            if (target_store and symptom == "stagnation" and "stage_index" in args
                    and args.get("has_valid_checkpoint") is True
                    and args.get("current_residual") is not None and "proposed_changes" not in args
                    and advice["next_step"] == "check_frozen_policy"):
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
            review = (dec.action == "reject_multi_variable_change" and "proposed_changes" not in args
                      and not configured)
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
                        compile_transaction_plan({}, {"recovery": dict(
                            symptom=symptom, current_residual=args["current_residual"],
                            proposed_changes=args.get("proposed_changes", configured))})
                    except ValueError:
                        blocked = "invalid_recovery_adjustment"
            if blocked:
                advice.pop("frozen_worker_step", None)
                return dict(status="ok", action="review_only", verdict=Verdict.BLOCKED.value, reason=blocked, memory=advice,
                            persisted=False, halted=sm.halted, attempt_number=dec.attempt_number, details={},
                            remaining_attempts=remaining)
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
            # Unfreezing unknown-interrupted writes cannot rely on a free-text operator string from LLM/MCP.
            return {
                "status": "error",
                "error_code": "oob_cli_required",
                "message": "Clearing unknown-interrupted requires out-of-band CLI: `omp-fluent recover-tx <run_dir> --tx <tx_id> --resolution <...> --operator <human>`.",
            }

        # --- L4: post ---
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
            if (spec_obj.get('schema_version') == 2 or spec_obj.get('execution') == 'regional_solve') and not args.get('observed_metrics'):
                return {'status': 'ok', **audit_run_flux(store, spec_obj)}
            return {"status": "ok", "source": "caller_supplied", "exploratory": True,
                    **reconcile_post_solve(spec_obj, dict(args.get("observed_metrics") or {}))}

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

        # --- L5: deliver ---
        if store and name in {'figure_render', 'report_build', 'approve_gate', 'distill_pitfall'}:
            denied = self._require_authorized_write(
                store,
                required_action='deliver',
                tool_name=name,
                require_grant=bool(store.get_kv('spec_snapshot_sha256')),
                block_when_interrupted=True,
            )
            if denied:
                return denied
        if store and name in {'figure_render', 'report_build', 'approve_gate', 'distill_pitfall'} and store.get_kv('spec_snapshot_sha256'):
            integrity = store.verify_spec_snapshot_integrity()
            if not integrity['ok']:
                return {'status':'error', 'error_code':'invalid_specification'}
            frozen = integrity['spec']
            if frozen.get('schema_version') == 2 or frozen.get('execution') == 'regional_solve':
                if name == 'figure_render' and frozen.get('figures'):
                    from omp_platform.viz.renderer import render_exploratory_figure_contract
                    from omp_platform.viz.solve_figures import render_solution
                    fig_id = str(args['figure_id'])
                    template = args.get('template', 'contour_2d')
                    backend = str(args.get('backend', 'auto')).strip().lower()
                    if fig_id.startswith('explore-'):
                        return render_exploratory_figure_contract(
                            store.run_dir,
                            figure_id=fig_id,
                            template=template,
                            backend=backend,
                            preset=str(args.get('preset') or 'thesis-cn'),
                        )
                    if template not in frozen['figures'] or backend == 'paraview':
                        return {'status':'unavailable', 'reason':'unplanned_template_or_backend'}
                    style = frozen.get('figure_style', {'preset': 'thesis-cn'})
                    if 'preset' in args:
                        style = {'preset': args['preset'], 'field_display': style.get('field_display')}
                    return render_solution(store, fig_id, template, **style)
                if name == 'approve_gate' and args.get('verdict') == Verdict.EVIDENCE_COMPLETE.value:
                    from omp_platform.post.solve_evidence import evidence_check
                    verify_live_project(store, integrity)
                    gate = args['gate_id']
                    if gate not in {'environment', 'inputs', 'solve_integrity', 'delivery'}:
                        return {'status':'error', 'error_code':'unknown_evidence_gate'}
                    if any(g['gate_id']==gate and g.get('approver') for g in store.list_gates()):
                        return {'status':'error','error_code':'human_gate_locked'}
                    evidence = evidence_check(store, frozen)
                    if evidence['verdict'] != Verdict.EVIDENCE_COMPLETE.value:
                        return {'status':'error', 'error_code':'insufficient_evidence', **evidence}
                    if gate == 'environment':
                        current = capability_matrix(DEFAULT_PROFILE, dimension=frozen['source']['dimension'],
                                                    mode='solver', backend_status=self.backend.backend_status)
                        txid = evidence['balance']['source']['tx_id']
                        tx = next(row for row in store.list_transactions() if row['tx_id']==txid)
                        original = json.loads(tx['request_json'])['context']['capabilities']
                        if (not current['profile_sha256'] or not current['build_id'] or
                                any(current[k]!=original[k] for k in ('profile_sha256','build_id','pyfluent_version'))):
                            return {'status':'error','error_code':'live_profile_changed'}

        if name == "figure_render":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            fig_id = str(args["figure_id"])
            backend = str(args.get("backend", "auto")).strip().lower()
            template = str(args.get("template") or "contour_2d")
            preset = str(args.get("preset") or "thesis-cn")
            if fig_id.startswith("explore-"):
                from omp_platform.viz.renderer import render_exploratory_figure_contract

                return render_exploratory_figure_contract(
                    store.run_dir,
                    figure_id=fig_id,
                    template=template,
                    backend=backend,
                    preset=preset,
                )
            res = render_figure_contract(
                store.run_dir,
                figure_id=fig_id,
                template=template,
                backend=backend,
                preset=preset,
            )
            registered: list[dict[str, Any]] = []
            for key, role in (("recipe_path", "figure_recipe"), ("manifest_path", "figure_manifest"), ("image_path", "figure_image")):
                p_str = res.get(key)
                if p_str and Path(p_str).is_file():
                    registered.append(store.register_artifact(path=Path(p_str), role=role, producer="figure_render"))
            if registered:
                res["artifacts"] = registered
            return res

        if name == "figure_audit":
            if args.get("manifest_path"):
                safe_m = self._confine(args["manifest_path"], must_exist=True)
                return {"status": "ok", **audit_figure_manifest(safe_m)}
            fig_path = self._confine(args["figure_path"], must_exist=True) if args.get("figure_path") else None
            if fig_path is None or not fig_path.is_file():
                return {"status": "ok", "verdict": Verdict.UNKNOWN.value, "reason": "figure_missing"}
            size_bytes = fig_path.stat().st_size
            file_sha = sha256_file(fig_path)
            if size_bytes == 0:
                return {
                    "status": "ok",
                    "verdict": Verdict.FAIL.value,
                    "reason": "empty_figure_file",
                    "path_name": fig_path.name,
                    "size_bytes": 0,
                    "sha256": file_sha,
                }
            try:
                import numpy as np
                from PIL import Image  # type: ignore[import-not-found]
            except Exception:
                return {
                    "status": "ok",
                    "verdict": Verdict.UNKNOWN.value,
                    "reason": "pillow_not_installed_for_pixel_qc",
                    "path_name": fig_path.name,
                    "size_bytes": size_bytes,
                    "sha256": file_sha,
                }
            try:
                with Image.open(fig_path) as img:
                    rgb = np.asarray(img.convert("RGB"))
            except Exception as exc:
                return {
                    "status": "ok",
                    "verdict": Verdict.FAIL.value,
                    "reason": f"unreadable_or_corrupt_image:{type(exc).__name__}",
                    "path_name": fig_path.name,
                    "size_bytes": size_bytes,
                    "sha256": file_sha,
                }
            qc = check_image_content(rgb)
            return {
                "status": "ok",
                "verdict": qc["verdict"],
                "reason": qc.get("reason"),
                "path_name": fig_path.name,
                "size_bytes": size_bytes,
                "sha256": file_sha,
                "qc": qc,
            }

        if name == "report_build":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            decisions = args.get("memory_decisions", [])
            learning = dict(status="ineligible", items=[])
            if decisions or store.get_kv("spec_snapshot_sha256"):
                denied = self._require_authorized_write(store, required_action="deliver", tool_name=name)
                if denied:
                    return denied
                try:
                    scope = open_memory(self.memory_root, run=store, allowed_roots=self.allowed_roots)
                except (OSError, ValueError, RuntimeError) as exc:
                    if decisions:
                        return dict(status="error", error_code=getattr(exc, "code", "memory_context_unavailable"))
                    learning = dict(status="unavailable", items=[])
                else:
                    if decisions:
                        store.record_memory_decisions(validate_decisions(scope.cards, decisions))
                    try:
                        learning = learn_on_delivery(store, scope)
                    except (OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError, sqlite3.Error) as exc:
                        learning = dict(status="unavailable", items=[], error_code=getattr(exc, "code", "invalid_evidence"))
            return dict(build_offline_report(store.run_dir), memory_learning=learning)

        if name == "approve_gate":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            requested = str(args["verdict"]).strip()
            if requested in {Verdict.PASS.value, Verdict.FAIL_ACCEPTED.value}:
                return {
                    "status": "error",
                    "error_code": "self_approval_forbidden",
                    "message": (
                        f"MCP cannot issue human sign-off verdict {requested!r}; "
                        "mechanical max is EVIDENCE-COMPLETE. Use out-of-band CLI sign-off."
                    ),
                }
            verdict_enum = Verdict(requested)
            res = store.set_gate(
                gate_id=str(args["gate_id"]),
                verdict=verdict_enum,
                reason=str(args.get("reason", "mcp_mechanical_update")),
            )
            return {"status": "ok", "gate": res}

        if name == "cleanup_run":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            dry_run = bool(args.get("dry_run", True))
            if not dry_run:
                denied = self._require_authorized_write(
                    store,
                    required_action="deliver",
                    tool_name="cleanup_run",
                    block_when_interrupted=True,
                )
                if denied is not None:
                    return denied
            return cleanup_run(
                store.run_dir,
                dry_run=dry_run,
                keep_latest_checkpoints=int(args.get("keep_latest_checkpoints", 0)),
            )

        if name == "distill_pitfall":
            if store is None:
                return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
            if store.has_unresolved_transactions():
                return {"status": "error", "error_code": "writes_frozen_interrupted"}
            project_bound = store.run_dir.parent.name == "runs" and store.get_kv("spec_snapshot_sha256")
            if project_bound:
                scope = open_memory(self.memory_root, run=store, allowed_roots=self.allowed_roots)
                if not scope.project:
                    raise MemoryError("invalid_memory_scope", "Expected a project-bound run")
                project = store.run_dir.parent.parent
                default_cand = resolve_confined_path(project / "memory/candidates", [project])
            else:
                default_cand = resolve_confined_path(self.memory_root / "candidates", [self.memory_root])
            if args.get("candidates_dir"):
                cand_dir = self._confine(args["candidates_dir"], must_exist=False)
                parts = {p.lower() for p in cand_dir.parts}
                if ("inputs" in parts or cand_dir.name.lower() != "candidates"
                        or (project_bound and cand_dir != default_cand)):
                    return {
                        "status": "error",
                        "error_code": "path_security_error",
                        "message": "distill_pitfall may only write inside a quarantine 'candidates/' directory.",
                    }
            else:
                cand_dir = default_cand
            res = distill_candidate(
                candidates_dir=cand_dir,
                title=str(args["title"]),
                solver_type=str(args["solver_type"]),
                turbulence=str(args["turbulence"]),
                error_code=str(args["error_code"]),
                symptom_pattern=str(args["symptom_pattern"]),
                minimal_fix=str(args["minimal_fix"]),
                verified_result=str(args["verified_result"]),
                evidence_ref=str(args["evidence_ref"]),
            )
            return {"status": "ok", **res}

        return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled tool: {name}"}


def _build_flat_signature(parameters: dict[str, Any]) -> inspect.Signature:
    """Build an explicit flat inspect.Signature so MCPServer exposes exact parameters instead of **kwargs."""
    props = parameters.get("properties") if isinstance(parameters.get("properties"), dict) else {}
    required = set(parameters.get("required") or [])
    params: list[inspect.Parameter] = []
    # Required params first, then optional params with default=None
    for key in props:
        if key in required:
            params.append(inspect.Parameter(key, inspect.Parameter.KEYWORD_ONLY, annotation=Any))
    for key in props:
        if key not in required:
            params.append(inspect.Parameter(key, inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Any))
    return inspect.Signature(parameters=params, return_annotation=dict[str, Any])


def resolve_default_allowed_roots(*, config_path: Path | None = None) -> list[Path]:
    """Resolve default allowed roots for production MCP path confinement.

    Priority: OMP_FLUENT_ALLOWED_ROOTS env var (os.pathsep-separated) -> config.toml workspace_root -> cwd.
    """
    raw_env = os.environ.get("OMP_FLUENT_ALLOWED_ROOTS", "").strip()
    if raw_env:
        roots = [Path(p.strip()).resolve() for p in raw_env.split(os.pathsep) if p.strip()]
        if roots:
            return roots
    try:
        from omp_fluent_mcp.config import load_config

        ws = load_config(config_path).workspace_root
        if ws:
            return [Path(ws).expanduser().resolve()]
    except Exception:  # noqa: BLE001
        pass
    return [Path.cwd().resolve()]


def build_mcp_app(
    server: OmpMcpServer | None = None,
    *,
    skills_root: str | Path | None = None,
    allowed_roots: Sequence[str | Path] | None = None,
) -> Any:
    """Bind all 29 pure-annotation tools and server-delivered Skills onto official ``mcp`` v2 MCPServer."""
    from mcp.server.mcpserver import MCPServer  # type: ignore[import-not-found]
    from mcp.types import ToolAnnotations  # type: ignore[import-not-found]

    if server is not None:
        srv = server
    else:
        roots = list(allowed_roots) if allowed_roots is not None else resolve_default_allowed_roots()
        srv = OmpMcpServer(allowed_roots=roots)
    extensions = build_skills_extensions(skills_root)
    app = MCPServer("omp-fluent", extensions=extensions)

    for spec in TOOL_CATALOG:
        def _make_handler(tool_name: str, schema: dict[str, Any]):
            def _handler(**kwargs: Any) -> dict[str, Any]:
                filtered = {k: v for k, v in kwargs.items() if v is not None}
                return srv.call_tool(tool_name, filtered)

            _handler.__name__ = tool_name
            _handler.__signature__ = _build_flat_signature(schema)  # type: ignore[attr-defined]
            return _handler

        app.add_tool(
            _make_handler(spec.name, spec.parameters),
            name=spec.name,
            description=f"[{spec.layer}/{spec.access}] {spec.description}",
            annotations=ToolAnnotations(
                readOnlyHint=spec.read_only_hint,
                destructiveHint=spec.destructive_hint,
            ),
        )
    return app


# Backwards-compatible alias for callers importing the v1 factory name.
build_fastmcp_app = build_mcp_app


def launcher() -> int:
    """Entrypoint for `omp-pyfluent-mcp` (official `mcp` v2 SDK stdio transport)."""
    try:
        app = build_mcp_app()
    except ImportError:
        print(
            "Official `mcp` v2 SDK is not installed in this interpreter. Install via `pip install -e .` inside `.venv`.",
            file=sys.stderr,
        )
        return 2
    app.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(launcher())
