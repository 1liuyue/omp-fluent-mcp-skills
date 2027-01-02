"""31-tool layered, stable-surface MCP server with official `mcp` SDK stdio binding."""
from __future__ import annotations

from copy import deepcopy
import os
import re
import secrets
import sqlite3
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

from omp_platform.memory import MemoryError, resolve_default_memory_root
from omp_platform.memory.context import open_memory
from omp_platform.memory.history import summary_receipt
from omp_platform.memory.incidents import incident_advice
from omp_platform.memory.orchestrator import STAGES, recommend
from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import RunStore, RunStoreError, grant_allows
from omp_platform.store._external import external_scope

from . import prompts
from .arguments import validate_arguments
from .catalog import TOOL_CATALOG
from .layers import check_layer_access
from .resources import TEMPLATE_URIS, URIS, complete_argument, read_resource, safe_run_id, updated_run_uris
from .skills_ext import build_skills_extensions

if TYPE_CHECKING:
    from .backends import FluentBackendProtocol


def create_backend(*args, **kwargs):
    """Resolve the native backend only for a session, keeping tool discovery independent."""
    from .backends import create_backend as backend_factory
    return backend_factory(*args, **kwargs)


_ERROR_STATES = frozenset({'error', 'blocked', 'failed', 'unavailable', 'unknown-interrupted', 'rolled_back'})
_NEXT = {
    'layer_blocked': 'Use set_workflow_phase for the suggested layer on this Run, then read run_status.',
    'permission_denied': 'This Run is stopped or locked read-only. Inspect run_status before continuing.',
    'run_not_found': 'Check the existing Run path. Use create_run only for a new task.',
    'run_required': 'Pass the initialized run_dir for this operation.',
    'session_bound_to_other_run': 'Use the bound Run or disconnect and verify exit before switching Runs.',
    'session_exit_not_verified': 'Inspect run_status.task.external_holds. Reconcile exit out of band; do not relaunch.',
    'external_exit_unverified': 'Inspect run_status.task.external_holds. Reconcile exit out of band; do not relaunch.',
    'path_security_error': 'Use a non-linked path inside an allowed workspace, outside protected write targets.',
    'unknown-interrupted': 'Writes remain frozen until the interrupted transaction is inspected via run_status and reconciled via recover_tx (or `omp-fluent recover-tx`).',
    'rolled_back': 'Inspect transaction_outcome and solve_monitor before considering any retry.',
    'spec_precheck_blocked': 'Review spec_precheck against the frozen inputs; preview again before committing.',
    'stale_preview': 'Repeat cfd_transaction with dry_run=true against the current binding. Do not resubmit a Job.',
    'execution_interval_changed': 'Read run_status and the current instruction; do not reuse the previous interval.',
    'basis_changed': 'Use case_inspect(verify_hashes=true) before publishing again. Do not resubmit the solve.',
    'figure_basis_changed': 'Inspect current source evidence before rendering again. Do not resubmit the solve.',
    'figure_recipe_mismatch': 'Check the planned figure, preset and current source; do not replace an existing receipt.',
    'figure_qc_failed': 'Inspect the image and figure_audit findings. Do not claim a complete delivery.',
    'manifest_integrity': 'Check the registered figure manifest and image hashes before publishing.',
    'live_solver_required': 'Check env_probe and api_discover(capabilities=true); a simulator cannot qualify a solve.',
    'lost_worker_lease': 'Stop new work. Check the original owner, external holds and transactions in run_status.',
}


def _failure(exc: Exception) -> dict[str, Any]:
    """Do not expose an SDK exception or connection file in a tool response."""
    reason = str(exc)
    if isinstance(exc, RunStoreError) and reason == 'external_exit_unverified:task_usage_unproven':
        return dict(status='error', error_code='external_exit_unverified', message=reason)
    if (isinstance(exc, RunStoreError) and re.fullmatch(r'[a-z][a-z0-9_]*', reason)
            or isinstance(exc, ValueError) and reason in _NEXT):
        return dict(status='error', error_code=reason, message=reason)
    if isinstance(exc, PathSecurityError):
        return dict(status='error', error_code='path_security_error', message='Workspace path rejected.')
    return dict(status='error', error_code='tool_error', message=type(exc).__name__)


def _explain(result):
    status = result.get('status')
    if status in _ERROR_STATES:
        code = result.get('error_code') or status
        if code in {'point_stopped', 'study_stopped', 'task_stopped'}:
            result['next_step'] = 'Stop. Do not retry, change Run or reacquire permission for this stopped task.'
        elif status in _NEXT or code in _NEXT:
            result.setdefault('next_step', _NEXT.get(status) or _NEXT[code])
        elif not result.get('message') or code == 'tool_error':
            # Keep the shared CLI check-project rejection unchanged when it already explains the cause.
            result.setdefault('next_step', 'Inspect the current evidence before changing state.')
    return result


class OmpMcpServer:
    """Session-isolated, stable-surface 31-tool MCP dispatcher."""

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
            from .backends import resolve_backend_mode
            self.backend_mode = resolve_backend_mode(backend_mode)
            self.backend = create_backend(self.backend_mode, work_dir=resolved_work_dir)
        self.allowed_roots = list(allowed_roots) if allowed_roots is not None else None
        self.memory_root = Path(memory_root).resolve() if memory_root else resolve_default_memory_root()
        self._bound_run_dir: Path | None = None
        self._session_config: dict[str, Any] = {}
        self._call_lock = threading.RLock()
        self.worker_id: str | None = None
        self.worker_preview = None
        self.execution_meter = None
        self.worker_slot = None
        self.connection_resources = None
        self.progress_lease: Any = None

    def release_connection(self, *, exited=None):
        resources, meter = self.connection_resources, self.execution_meter
        self.connection_resources = self.execution_meter = self.worker_slot = None
        self._bound_run_dir = None
        self._session_config = {}
        with resources:
            if exited is False or meter.external_pending:
                meter.finish('session_exit_not_verified', verified_end=False)

    def _render(self, store, render, *args, **kwargs):
        from contextlib import ExitStack
        from omp_platform.jobs.supervision import slot_requirements, workstation_slot

        identity = store.task_identity()
        if not identity or not identity['budget'].get('include_postprocess'):
            return render(*args, **kwargs)
        spec = store.verify_spec_snapshot_integrity()['spec']
        with ExitStack() as stack:
            if store.execution_meter is not None:
                store.execution_meter.check()  # Included in this session; do not double debit.
            else:
                if not self.worker_id:
                    stack.enter_context(workstation_slot(**slot_requirements(spec, cores=1)))
                stack.enter_context(store.reserve_execution('render', 1, None, flexible=True))
            return render(*args, **kwargs)
    @staticmethod
    def list_tools() -> list[dict[str, Any]]:
        """Return the stable 31-tool catalog with pure MCP ToolAnnotations."""
        return [
            {
                "name": spec.name,
                "description": f"[{spec.layer}/{spec.access}] {spec.description}",
                "inputSchema": deepcopy(spec.parameters),
                "annotations": {
                    "readOnlyHint": spec.read_only_hint,
                    "destructiveHint": spec.destructive_hint,
                },
            }
            for spec in TOOL_CATALOG
        ]

    @staticmethod
    def list_resources():
        return [dict(uri=uri, name=uri.split("/")[-1], mime_type="application/json") for uri in URIS]

    @staticmethod
    def list_resource_templates():
        return [dict(uri_template=uri, name=uri.split("/")[-1], mime_type="application/json")
                for uri in TEMPLATE_URIS]

    @staticmethod
    def list_prompts():
        return prompts.list_prompts()

    @staticmethod
    def get_prompt(name, arguments):
        return prompts.get_prompt(name, arguments)

    def read_resource(self, uri):
        return read_resource(self, uri)

    def _confine(self, raw_path: str | Path, *, must_exist: bool = False) -> Path:
        if self.allowed_roots is not None:
            return resolve_confined_path(str(raw_path), self.allowed_roots, must_exist=must_exist)
        return Path(raw_path).resolve()

    @staticmethod
    def _has_spec(store):
        return bool(store.get_kv('spec_snapshot_sha256') or store.get_run_meta().get('spec_sha256')
                    or (store.run_dir / 'input' / 'spec-snapshot.json').exists())

    @staticmethod
    def _snapshot_error(store, integrity):
        if not integrity['ok']:
            return dict(status='error', error_code=integrity['error_code'], message=integrity['reason'])
        if integrity.get('spec') is not None and not (
                store.get_kv('spec_snapshot_sha256') and store.get_run_meta().get('spec_sha256')):
            return dict(status='error', error_code='missing_snapshot_anchor')
        return None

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
        # Only a never-authorized, unfrozen offline Run has the historical write exception.
        # Proposals and risk-reducing stops are not requests for an execution interval.
        if require_grant or required_action in {'mesh', 'deliver'}:
            if not grant_allows(store.get_active_grant(), required_action):
                action_hint = f" allowing '{required_action}'" if required_action else ""
                return {
                    "status": "error",
                    "error_code": "permission_denied",
                    "message": (
                        f"The current execution scope{action_hint} does not allow {tool_name}."
                    ),
                }
        if block_when_interrupted:
            unresolved = store.has_unresolved_transactions()
            if unresolved:
                ids = [f"{t['tx_id']}({t['status']})" for t in unresolved]
                unknown = any(row['status'] == 'unknown-interrupted' for row in unresolved)
                return {
                    "status": "error",
                    "error_code": "writes_frozen_interrupted",
                    "message": f"{tool_name} is blocked by unresolved transactions: {', '.join(ids)}.",
                    "next_step": _NEXT['unknown-interrupted'] if unknown else
                                 'Read solve_monitor and run_status for the pending owner. Do not take over.',
                    "unresolved_transactions": unresolved,
                }
        return None

    @staticmethod
    def _contract(name, args):
        if name == 'report_build':
            return 'build-report'
        if name == 'solve_control':
            action = str(args.get('action', '')).strip().lower()
            if action in ('submit', 'retry'):
                return 'solve ' + action
        if name in {'run_status', 'case_inspect', 'solve_control', 'cfd_transaction', 'flux_audit',
                    'validation_audit', 'recovery_diagnose', 'figure_audit', 'figure_render',
                    'approve_gate', 'solve_monitor', 'mesh_audit'}:
            return name
        return None

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._call_with_preview(name, arguments)[0]

    def _call_with_preview(self, name, arguments):
        from omp_platform.post.outcomes import project_result, wire_result
        with self._call_lock:
            args = {} if arguments is None else arguments
            result = validate_arguments(name, args)
            if result is None:
                try:
                    result = self._call_tool_locked(name, args)
                except (RunStoreError, PathSecurityError, sqlite3.Error, OSError) as exc:
                    result = _failure(exc)
            if 'command_outcome' not in result:
                contract = self._contract(name, args if isinstance(args, dict) else {})
                if contract:
                    result = project_result(contract, result)
            preview = None
            if (name in ("figure_render", "figure_audit") and isinstance(args, dict)
                    and args.get("return_image") is True):
                from .handlers_deliver import figure_preview
                preview = figure_preview(self, args, result)
            return wire_result(_explain(result)), preview

    def _call_tool_locked(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        from omp_platform.project import CleanupError, ProjectError
        from omp_platform.project.manager import verify_live_project
        from omp_platform.tx import SagaError
        from .backends import BackendUnavailableError

        args = arguments
        run_dir = args.get("run_dir")
        store: RunStore | None = None
        if run_dir is not None:
            path = self._confine(run_dir)
            if any(part.rstrip(' .').casefold() in {'inputs', 'input', '.evidence'} for part in path.parts):
                raise PathSecurityError('protected_run_path')
            if path.parent.name == 'runs':
                self._confine(path.parent.parent, must_exist=True)
            args = dict(args, run_dir=str(path))
            run_dir = str(path)
            if name != 'create_run':
                candidate = RunStore(path)
                db = resolve_confined_path(candidate.db_path, [path])
                if db.is_file():
                    store = candidate
                    if self._bound_run_dir == store.run_dir or self.worker_id:
                        store.execution_meter = self.execution_meter

        blocked = check_layer_access(tool_name=name, session_id=self.session_id, store=store)
        if blocked is not None:
            return blocked

        try:
            if store and name not in {'set_workflow_phase', 'recover_tx'} and args.get('action') not in {'interrupt', 'revoke'}:
                resolve_confined_path(store.run_dir / 'input' / 'spec-snapshot.json', [store.run_dir])
            if (self.backend.connected and self._bound_run_dir is not None and run_dir
                    and name in {"cfd_transaction", "solve_monitor", "solve_control", "switch_to_solver"}
                    and Path(run_dir).resolve() != self._bound_run_dir):
                return {"status": "error", "error_code": "session_bound_to_other_run"}
            if (store is not None and (self.backend.backend_status != 'simulated' or store.run_dir.parent.name == 'runs')
                    and (name in {"switch_to_solver", "cfd_transaction"}
                         or (name == "solve_control" and args.get("action") != "interrupt"))):
                if name != "cfd_transaction":
                    integrity = store.verify_spec_snapshot_integrity()
                    verify_live_project(store, integrity)
                if self.backend.backend_status != 'simulated' and self.backend.connected and self._bound_run_dir != store.run_dir:
                    return {"status": "error", "error_code": "session_bound_to_other_run",
                            "message": "Connect with the target run_dir before live operations."}
            if (store and self.backend.backend_status == "available" and
                    (name in {"connect", "switch_to_solver"} or (name == "cfd_transaction" and not args.get("dry_run"))
                     or (name == "solve_control" and args.get("action") not in {"interrupt", "pause"}))):
                if store.execution_meter is not None:
                    store.execution_meter.check()
            if store and name == "solve_monitor":
                from omp_platform.post.outcomes import project_result
                with store.read_snapshot() as view:
                    response = self._dispatch(name, args, view)
                    response = project_result(name, response, store=view, scope='solve')
            else:
                with external_scope(self.worker_slot, self.execution_meter):
                    try:
                        response = self._dispatch(name, args, store)
                        # A legacy simulated connect() may omit run_dir; bind at its first actual write.
                        if (store and self.backend.connected and self._bound_run_dir is None
                                and self.backend.backend_status == 'simulated' and name == 'cfd_transaction'
                                and response.get('tx_id')):
                            self._bound_run_dir = store.run_dir
                    finally:
                        # A rollback may itself close the owned solver. Do not overwrite its
                        # reservation if the next request goes straight to connect.
                        if name == 'cfd_transaction' and self.connection_resources is not None and not self.backend.connected:
                            self.release_connection()
        except BackendUnavailableError as exc:
            response = {"status": "unavailable", "error_code": exc.code, "message": str(exc)}
        except SagaError as exc:
            response = {"status": "error", "error_code": exc.code, "message": str(exc)}
        except ProjectError as exc:
            return exc.as_dict()
        except (CleanupError, MemoryError) as exc:
            return {"status": "error", "error_code": exc.code, "message": str(exc)}
        except (RunStoreError, OSError, sqlite3.Error, KeyError, ValueError, RuntimeError, ArithmeticError) as exc:
            response = _failure(exc)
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
        contract = self._contract(name, args)
        if contract and 'command_outcome' not in response and name not in ('solve_monitor', 'mesh_audit'):
            from omp_platform.post.outcomes import project_result
            preview = response.get('status') == 'preview'
            scope = 'preview' if preview else None
            if name == 'cfd_transaction' and isinstance(args.get('patch'), dict) and args['patch'].get('build_mesh') and not preview:
                scope = 'mesh'
            if name in ('solve_control', 'cfd_transaction') and not scope:
                scope = 'solve'
            depth = 'full' if name == 'report_build' and response.get('status') == 'ok' else 'summary'
            # A projection error must never turn a completed write into a failed transaction.
            try:
                return project_result(contract, response, store=store, depth=depth, scope=scope)
            except (RunStoreError, OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
                response['assessment_error'] = dict(reason_code='assessment_unavailable', error_type=type(exc).__name__)
                return project_result(contract, response)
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
        from .handlers_frame import FRAME_TOOL_NAMES, handle_frame_tool
        from .handlers_mesh import MESH_TOOL_NAMES, handle_mesh_tool
        from .handlers_post import POST_TOOL_NAMES, handle_post_tool
        from .handlers_solve import SOLVE_TOOL_NAMES, handle_solve_tool

        if name in FRAME_TOOL_NAMES:
            return handle_frame_tool(self, name, args, store)
        if name in MESH_TOOL_NAMES:
            return handle_mesh_tool(self, name, args, store)
        if name in SOLVE_TOOL_NAMES:
            return handle_solve_tool(self, name, args, store)
        if name in POST_TOOL_NAMES:
            return handle_post_tool(self, name, args, store)

        # --- L5: deliver ---
        if store and name in {"figure_render", "report_build", "approve_gate", "distill_pitfall"}:
            denied = self._require_authorized_write(
                store, required_action="deliver", tool_name=name, require_grant=self._has_spec(store))
            if denied:
                return denied
            integrity = store.verify_spec_snapshot_integrity()
            if error := self._snapshot_error(store, integrity):
                return error
            store.require_task_not_stopped(integrity)
            frozen = integrity.get("spec") or {}
            if (name == "figure_render" and not args["figure_id"].startswith("explore-")
                    and frozen.get("schema_version") == 4):
                from omp_platform.viz.solve_figures import render_solution

                options = {key: args[key] for key in ("backend", "revision") if key in args}
                result = self._render(store, render_solution, store, args["figure_id"],
                                      args.get("template"), args.get("preset"), **options)
                if "revision" in options:
                    from omp_platform.post.report import build_offline_report

                    grant = store.get_active_grant()
                    report = build_offline_report(store.run_dir, grant_id=grant["grant_id"] if grant else None)
                    result["report_path"] = report["report_path"]
                return result
            if name == "figure_render" and "revision" in args:
                raise ValueError("invalid_figure_revision")

        if name in {"figure_render", "figure_audit", "report_build", "approve_gate", "cleanup_run", "distill_pitfall"}:
            from .handlers_deliver import handle_deliver_tool

            return handle_deliver_tool(self, name, args, store)

        return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled tool: {name}"}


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
    """Bind all 31 pure-annotation tools and server-delivered Skills onto official ``mcp`` v2 MCPServer."""
    from contextlib import asynccontextmanager
    from functools import partial, wraps
    import json

    import anyio
    from mcp.server.elicitation import render_elicitation_schema
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ResourceError, ResourceNotFoundError
    from mcp.server.mcpserver.resources import FunctionResource, ResourceSecurity
    from .output_schemas import get_output_model
    from mcp.server.mcpserver.tools import Tool
    from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase, FuncMetadata
    from mcp.shared.exceptions import MCPError
    from mcp.types import (
        INVALID_PARAMS, CallToolResult, Completion, ElicitRequest, ElicitRequestFormParams, ElicitResult,
        ImageContent, InputRequiredResult, ResourceTemplateReference, TextContent, ToolAnnotations,
    )
    from mcp_types.version import MODERN_PROTOCOL_VERSIONS
    from pydantic import BaseModel, ConfigDict

    if server is not None:
        srv = server
    else:
        roots = list(allowed_roots) if allowed_roots is not None else resolve_default_allowed_roots()
        srv = OmpMcpServer(allowed_roots=roots)

    class WireArguments(ArgModelBase):
        # No declared Pydantic fields: SDK pre_parse_json must not reinterpret strings as
        # arrays/numbers. Preserve unknown keys and explicit null for the common validator.
        model_config = ConfigDict(extra='allow')

        def model_dump_one_level(self):
            return {'arguments': self.model_extra}

    class CleanupElicitation(BaseModel):
        model_config = ConfigDict(strict=True)
        confirm: bool
        note: str = ""

    async def confirm_cleanup(ctx, arguments):
        run_id = safe_run_id(arguments["run_dir"]) or "unnamed"
        keep = arguments.get("keep_latest_checkpoints", 1)
        message = f"Delete intermediate checkpoints for run_id={run_id}, keep_latest_checkpoints={keep}?"
        try:
            if ctx.session.protocol_version in MODERN_PROTOCOL_VERSIONS:
                # Modern clients answer on a retry. MCPServer seals request_state to the tool and arguments.
                if ctx.input_responses is None and ctx.request_state is None:
                    form = ElicitRequestFormParams(
                        message=message, requested_schema=render_elicitation_schema(CleanupElicitation))
                    return InputRequiredResult(input_requests={"cleanup": ElicitRequest(params=form)},
                                               request_state="cleanup")
                reply = (ctx.input_responses or {}).get("cleanup")
                return (ctx.request_state == "cleanup" and isinstance(reply, ElicitResult)
                        and reply.action == "accept" and CleanupElicitation.model_validate(reply.content).confirm)
            reply = await ctx.elicit(message, CleanupElicitation)
            return reply.action == "accept" and reply.data.confirm
        except Exception:
            # A malformed reply or lost back-channel cannot authorize deletion.
            return False

    async def notify(target, method, *args):
        if target is not None:
            try:
                await getattr(target, method)(*args)
            except Exception:
                # Transport errors must not change the tool result. Cancellation propagates.
                pass

    async def publish_updates(ctx, name, arguments):
        try:
            uris = await anyio.to_thread.run_sync(updated_run_uris, srv.allowed_roots, name, arguments)
            for uri in uris:
                await notify(ctx, "notify_resource_updated", uri)
                # notify_resource_updated only reaches subscriptions/listen streams.
                if ctx.session.protocol_version not in MODERN_PROTOCOL_VERSIONS:
                    await notify(ctx.session, "send_resource_updated", uri)
        except Exception:
            # A path can disappear between commit and notification.
            pass

    def log_code(value):
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,79}", value) else None

    async def invoke(name, arguments, ctx=None):
        confirmed = True
        if (name == "cleanup_run" and arguments.get("dry_run") is False
                and validate_arguments(name, arguments) is None and ctx is not None
                and getattr(ctx.client_capabilities, "elicitation", None) is not None):
            confirmed = await confirm_cleanup(ctx, arguments)
            if isinstance(confirmed, InputRequiredResult):
                return confirmed

        await notify(ctx, "report_progress", 0, 2, f"Starting {name}")
        await notify(ctx, "info", dict(event="tool_start", tool=name))
        if confirmed:
            payload, preview = await anyio.to_thread.run_sync(srv._call_with_preview, name, arguments)
        else:
            payload = dict(status="blocked", error_code="elicitation_declined",
                           message="Destructive cleanup was not confirmed.",
                           next_step="Re-run with dry_run=true to preview or confirm explicitly.")
            preview = None
        status = log_code(payload.get("status")) or "unknown"
        await notify(ctx, "report_progress", 2, 2, f"Completed {name}: {status}")
        await notify(ctx, "info", dict(event="tool_finish", tool=name, status=status,
                                       error_code=log_code(payload.get("error_code"))))
        if ctx is not None and status not in _ERROR_STATES and status not in {"preview", "unknown"}:
            await publish_updates(ctx, name, arguments)
        content = [TextContent(type='text', text=json.dumps(payload, ensure_ascii=False, allow_nan=False))]
        if preview:
            content.append(ImageContent(type="image", data=preview, mime_type="image/png"))
        return CallToolResult(
            content=content,
            structured_content=payload, is_error=payload.get('status') in _ERROR_STATES,
        )

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            # EOF releases only this server's own session, through the usual exit-proof path.
            if srv.backend.connected or srv.connection_resources is not None:
                with anyio.CancelScope(shield=True):
                    result = await anyio.to_thread.run_sync(srv.call_tool, 'disconnect', {})
                    if result.get('status') != 'ok':
                        print('Owned session exit not verified; inspect run_status.', file=sys.stderr)

    tools = [Tool(
        fn=partial(invoke, item['name']), is_async=True, context_kwarg="ctx",
        name=item['name'], description=item['description'], parameters=item['inputSchema'],
        annotations=ToolAnnotations(**item['annotations']),
        fn_metadata=FuncMetadata(arg_model=WireArguments, output_model=get_output_model(item["name"])),
    ) for item in srv.list_tools()]

    def resource_json(uri):
        try:
            data = read_resource(srv, uri, skills_root)
        except ValueError as exc:
            if str(exc) in {"resource_not_found", "unknown_resource"}:
                raise ResourceNotFoundError("resource_not_found") from None
            raise ResourceError("resource_unavailable") from None
        return json.dumps(data, ensure_ascii=False, allow_nan=False)

    resources = [FunctionResource(**item, fn=partial(resource_json, item["uri"])) for item in srv.list_resources()]
    app = MCPServer('omp-fluent', tools=tools, resources=resources,
                    extensions=build_skills_extensions(skills_root), lifespan=lifespan)

    def register_prompt(fn):
        @app.prompt()
        @wraps(fn)
        def render(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except ValueError as exc:
                raise MCPError(code=INVALID_PARAMS, message=str(exc)) from None

    for fn in prompts.PROMPTS.values():
        register_prompt(fn)

    @app.completion()
    async def complete(ref, argument, context):
        ref_id = ref.uri if isinstance(ref, ResourceTemplateReference) else ref.name
        values, has_more = await anyio.to_thread.run_sync(
            complete_argument, srv.allowed_roots, ref.type, ref_id, argument.name,
            argument.value, context.arguments if context else None)
        return Completion(values=values, has_more=has_more)

    security = ResourceSecurity(reject_path_traversal=True, reject_absolute_paths=True, reject_null_bytes=True)

    @app.resource(TEMPLATE_URIS[0], name="runs", mime_type="application/json", security=security)
    def runs(slug: str):
        return resource_json(TEMPLATE_URIS[0].format(slug=slug))

    def register_run(template):
        @app.resource(template, name=template.rsplit("/", 1)[1], mime_type="application/json", security=security)
        def read_run(slug: str, run_id: str):
            return resource_json(template.format(slug=slug, run_id=run_id))

    for template in TEMPLATE_URIS[1:]:
        register_run(template)
    return app


# Backwards-compatible alias for callers importing the v1 factory name.
build_fastmcp_app = build_mcp_app


def launcher() -> int:
    """Entrypoint for `omp-pyfluent-mcp` (official `mcp` v2 SDK stdio transport)."""
    import warnings

    try:
        from mcp.shared.exceptions import MCPDeprecationWarning

        app = build_mcp_app()
    except ImportError:
        print(
            "Official `mcp` v2 SDK is not installed in this interpreter. Install via `pip install -e .` inside `.venv`.",
            file=sys.stderr,
        )
        return 2
    # The SDK warns on every log frame and prints host source paths to stderr.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="The logging capability is deprecated",
                                category=MCPDeprecationWarning)
        app.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(launcher())
