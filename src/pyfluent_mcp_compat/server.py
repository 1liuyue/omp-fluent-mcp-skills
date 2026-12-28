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
from typing import TYPE_CHECKING, Any, Sequence

from omp_platform.memory import MemoryError, resolve_default_memory_root
from omp_platform.memory.context import open_memory
from omp_platform.memory.history import summary_receipt
from omp_platform.memory.incidents import incident_advice
from omp_platform.memory.orchestrator import STAGES, recommend
from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import Verdict

from .catalog import TOOL_CATALOG
from .layers import check_layer_access
from .skills_ext import build_skills_extensions

if TYPE_CHECKING:
    from .backends import FluentBackendProtocol


def create_backend(*args, **kwargs):
    """Resolve the native backend only for a session, keeping tool discovery independent."""
    from .backends import create_backend as backend_factory
    return backend_factory(*args, **kwargs)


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
            from .backends import resolve_backend_mode
            self.backend_mode = resolve_backend_mode(backend_mode)
            self.backend = create_backend(self.backend_mode, work_dir=resolved_work_dir)
        self.allowed_roots = list(allowed_roots) if allowed_roots is not None else None
        self.memory_root = Path(memory_root).resolve() if memory_root else resolve_default_memory_root()
        self._bound_run_dir: Path | None = None
        self._session_config: dict[str, Any] = {}
        self._call_lock = threading.RLock()
        self.worker_id: str | None = None
        self.progress_lease: Any = None

    @staticmethod
    def list_tools() -> list[dict[str, Any]]:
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
        from omp_platform.project import CleanupError, ProjectError
        from omp_platform.project.manager import verify_live_project
        from omp_platform.tx import SagaError
        from .backends import BackendUnavailableError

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
                store,
                required_action="deliver",
                tool_name=name,
                require_grant=bool(store.get_kv("spec_snapshot_sha256")),
                block_when_interrupted=True,
            )
            if denied:
                return denied
        if store and name in {"figure_render", "report_build", "approve_gate", "distill_pitfall"} and store.get_kv("spec_snapshot_sha256"):
            integrity = store.verify_spec_snapshot_integrity()
            if not integrity["ok"]:
                return {"status": "error", "error_code": "invalid_specification"}
            frozen = integrity["spec"]
            if frozen.get("schema_version") == 2 or frozen.get("execution") == "regional_solve":
                if name == "figure_render" and frozen.get("figures"):
                    from omp_platform.viz.renderer import render_exploratory_figure_contract
                    from omp_platform.viz.solve_figures import render_solution

                    fig_id = str(args["figure_id"])
                    template = args.get("template", "contour_2d")
                    backend = str(args.get("backend", "auto")).strip().lower()
                    if fig_id.startswith("explore-"):
                        return render_exploratory_figure_contract(
                            store.run_dir,
                            figure_id=fig_id,
                            template=template,
                            backend=backend,
                            preset=str(args.get("preset") or "thesis-cn"),
                        )
                    if template not in frozen["figures"] or backend == "paraview":
                        return {"status": "unavailable", "reason": "unplanned_template_or_backend"}
                    style = frozen.get("figure_style", {"preset": "thesis-cn"})
                    if "preset" in args:
                        style = {"preset": args["preset"], "field_display": style.get("field_display")}
                    return render_solution(store, fig_id, template, **style)
                if name == "approve_gate" and args.get("verdict") == Verdict.EVIDENCE_COMPLETE.value:
                    from omp_platform.post.solve_evidence import evidence_check

                    verify_live_project(store, integrity)
                    gate = args["gate_id"]
                    if gate not in {"environment", "inputs", "solve_integrity", "delivery"}:
                        return {"status": "error", "error_code": "unknown_evidence_gate"}
                    if any(g["gate_id"] == gate and g.get("approver") for g in store.list_gates()):
                        return {"status": "error", "error_code": "human_gate_locked"}
                    evidence = evidence_check(store, frozen)
                    if evidence["verdict"] != Verdict.EVIDENCE_COMPLETE.value:
                        return {"status": "error", "error_code": "insufficient_evidence", **evidence}
                    if gate == "environment":
                        from .profile import DEFAULT_PROFILE, capability_matrix
                        current = capability_matrix(
                            DEFAULT_PROFILE,
                            dimension=frozen["source"]["dimension"],
                            mode="solver",
                            backend_status=self.backend.backend_status,
                        )
                        txid = evidence["balance"]["source"]["tx_id"]
                        tx = next(row for row in store.list_transactions() if row["tx_id"] == txid)
                        original = json.loads(tx["request_json"])["context"]["capabilities"]
                        if (
                            not current["profile_sha256"]
                            or not current["build_id"]
                            or any(current[k] != original[k] for k in ("profile_sha256", "build_id", "pyfluent_version"))
                        ):
                            return {"status": "error", "error_code": "live_profile_changed"}

        if name in {"figure_render", "figure_audit", "report_build", "approve_gate", "cleanup_run", "distill_pitfall"}:
            from .handlers_deliver import handle_deliver_tool

            return handle_deliver_tool(self, name, args, store)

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
