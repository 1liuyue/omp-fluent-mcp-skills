from __future__ import annotations

import ast
import asyncio
import hashlib
import os
import re
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ansys.fluent.mcp.common.errors import (
    BackendUnavailableError,
    InvalidArgumentsError,
    NotConnectedError,
    UpstreamError,
)
from ansys.fluent.mcp.common.validation import validate_python_source

from ansys.fluent.mcp.solve.backends.pyfluent import PyFluentBackend

from ._transcript_fence import (
    _TRANSCRIPT_FENCE_TOKENS,
    _ReportTranscriptFence,
    _merge_transcript_capture,
)
from ._workflow_guard import (
    arm_workflow_reuse,
    workflow_conflict_result,
    workflow_reuse_arguments_result,
)
from .catalog import choose_catalog_policy, install_api_help_patch
from .contracts import (
    _WORKFLOW_METHODS,
    _calls_attr,
    contract_error,
    contract_violations,
    contract_warnings,
)
from .error_receipt import error_envelope, recovery_directive
from .error_receipt_typed import (
    coerce_connect_result,
    coerce_run_code_result,
    connect_error_result,
    run_code_error_result,
)
from .operations import SessionLifecycle
from .profile import connect_gate, package_versions
from ._upstream_bridge import (
    attach_resilient_mode,
    get_connection_diagnostics,
    register_connection_finalizer,
)
from .upstream import arm_solver_adoption, attach_operation_guard, is_detached


_FLUENT_ERROR_LINE_RE = re.compile(r"(?im)^\s*Error(?:\s+Object)?\s*:\s*(.+?)\s*$")


def _fluent_error_text(*texts: Any) -> str | None:
    """Return the first Fluent TUI error line found in captured output, if any."""
    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        match = _FLUENT_ERROR_LINE_RE.search(text)
        if match:
            return match.group(1).strip() or match.group(0).strip()
    return None


from ._helpers import path_probe_error as _path_probe_error


from ._backend_fields import FieldMonitorMixin
from ._backend_meshing import MeshingParametricMixin
from ._backend_resilience import SnapshotResilienceMixin
from ._backend_settings import SettingsInspectionMixin


class CompatPyFluentBackend(
    SettingsInspectionMixin,
    FieldMonitorMixin,
    SnapshotResilienceMixin,
    MeshingParametricMixin,
    PyFluentBackend,
):
    """PyFluent backend facade composing settings, field, resilience and meshing mixins."""

    def __init__(self, **kwargs: Any) -> None:
        install_api_help_patch()
        super().__init__(**kwargs)
        self._lifecycle = SessionLifecycle()
        attach_operation_guard(self, self._lifecycle)
        self._catalog_disabled_after_memory_error = False
        self._call_notes: list[str] = []
        self._journal_state: dict[str, Any] | None = None
        self._resilient_events: deque[dict[str, Any]] = deque(maxlen=200)
        self._case_path: str | None = None

    async def connect(self, **kwargs: Any) -> Any:
        from ansys.fluent.mcp.common.models import ConnectResult

        resilient_mode = bool(kwargs.pop("resilient_mode", False))
        resilient_checkpoint_dir = kwargs.pop("resilient_checkpoint_dir", None)
        resilient_keep_last = kwargs.pop("resilient_keep_last", 5)
        resilient_include_data = kwargs.pop("resilient_include_data", True)
        resilient_pool_size = kwargs.pop("resilient_pool_size", 1)
        resilient_auto_checkpoint = kwargs.pop("resilient_auto_checkpoint", True)
        resilient_auto_rollback = kwargs.pop("resilient_auto_rollback", True)
        resilient_journal_max_ops = kwargs.pop("resilient_journal_max_ops", 10000)
        resilient_pool_launch_kwargs = kwargs.pop("resilient_pool_launch_kwargs", None)
        pyfluent_log_file = kwargs.pop("pyfluent_log_file", None)

        # Windows UNC cwd guard (\\server\share fails in Fluent launcher)
        raw_cwd = kwargs.get("cwd") or (kwargs.get("connect_kwargs") or {}).get("cwd")
        if isinstance(raw_cwd, str) and (raw_cwd.startswith("\\\\") or raw_cwd.startswith("//")):
            return connect_error_result(
                error_code="invalid_fluent_path",
                message=f"Windows UNC path cannot be used as Fluent cwd: {raw_cwd!r}",
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments",
                    hint="use a local drive path or mapped drive as Fluent cwd",
                ),
                backend_kind=self.kind,
            )

        if pyfluent_log_file or os.getenv("OMP_PYFLUENT_LOG_FILE", "").strip() == "1":
            try:
                from ansys.fluent.core.utils.logging import set_global_level, get_logger

                get_logger("pyfluent.networking").setLevel("WARNING")
                set_global_level("INFO")
            except Exception:  # noqa: BLE001
                pass

        if error := self._lifecycle.busy_error():
            return connect_error_result(
                error_code="operation_in_progress",
                message=str(error),
                error_class="busy",
                recovery=recovery_directive(
                    "wait",
                    hint="call session_status and wait until state=finished; do not retry yet",
                ),
                backend_kind=self.kind,
            )
        gate = self._profile_gate()
        if gate is not None:
            gate_recovery = gate.get("recovery")
            if not (
                isinstance(gate_recovery, dict)
                and gate_recovery.get("kind") in {"retry", "wait", "fix_arguments", "confirm", "reconnect", "rollback", "escalate_human", "none"}
            ):
                gate_recovery = recovery_directive("fix_arguments")
            gate_class = gate.get("error_class")
            if gate_class not in {
                "precondition",
                "validation",
                "probe",
                "configuration",
                "unavailable",
                "busy",
                "output",
                "integrity",
                "permission",
                "internal",
            }:
                gate_class = "configuration"
            return connect_error_result(
                error_code=str(gate.get("error_code") or "profile_configuration_error"),
                message=str(gate.get("message") or "profile configuration error"),
                error_class=gate_class,
                recovery=gate_recovery,
                details=gate.get("details"),
                backend_kind=self.kind,
            )
        async with self._lifecycle.track("connect", cwd=kwargs.get("cwd")) as finish:
            result = await super().connect(**kwargs)
            if result.status == "ok":
                for key in ("case_file_name", "case_data_file_name"):
                    value = kwargs.get(key)
                    if isinstance(value, str) and value:
                        self._case_path = value
                solver_now = getattr(self, "_solver", None)
                if solver_now is not None:
                    def _on_finalize() -> None:
                        self._journal_state = None
                        self._call_notes.append("connection_finalizer_invoked")

                    register_connection_finalizer(solver_now, _on_finalize)
                if resilient_mode:
                    is_clean_launch = not any(
                        kwargs.get(k) for k in ("ip", "port", "server_info_file", "case_file_name", "case_data_file_name")
                    )
                    try:
                        await asyncio.to_thread(
                            self._enable_resilient,
                            checkpoint_dir=resilient_checkpoint_dir,
                            keep_last=resilient_keep_last,
                            include_data=resilient_include_data,
                            pool_size=resilient_pool_size,
                            auto_checkpoint=resilient_auto_checkpoint,
                            auto_rollback=resilient_auto_rollback,
                            journal_max_ops=resilient_journal_max_ops,
                            pool_launch_kwargs=resilient_pool_launch_kwargs,
                            journal_complete=is_clean_launch,
                        )
                    except Exception as exc:  # noqa: BLE001 - fail closed on requested resilient mode
                        await self.disconnect()
                        error_res = connect_error_result(
                            error_code="resilient_enable_failed",
                            message=f"{type(exc).__name__}: {exc}",
                            error_class="configuration",
                            recovery=recovery_directive(
                                "retry",
                                retryable=True,
                                hint="inspect details.diagnostic and retry with valid resilient options",
                            ),
                            details={
                                "diagnostic": {
                                    "exception": type(exc).__name__,
                                    "message": str(exc),
                                }
                            },
                            backend_kind=self.kind,
                        )
                        finish(error_res)
                        return error_res
            finish(result)
        return coerce_connect_result(result, backend_kind=self.kind)

    async def disconnect(self) -> Any:
        try:
            result = await super().disconnect()
            self._case_path = None
            self._resilient_events.clear()
            return result
        except Exception as exc:  # noqa: BLE001 - tolerate remote wait_process_finished error
            if type(exc).__name__ == "UnsupportedRemoteFluentInstance":
                self._solver = None
                self._journal_state = None
                self._case_path = None
                self._resilient_events.clear()
                return {"status": "ok", "note": "remote session disconnected (wait_process_finished skipped)"}
            raise

    def _enable_resilient(
        self,
        *,
        checkpoint_dir: Any,
        keep_last: int,
        include_data: bool,
        pool_size: int,
        auto_checkpoint: bool = True,
        auto_rollback: bool = True,
        journal_max_ops: int = 10000,
        pool_launch_kwargs: dict[str, Any] | None = None,
        journal_complete: bool = False,
    ) -> None:
        from ansys.fluent.core.resilient import (
            CheckpointConfig,
            PoolConfig,
            ResilientConfig,
        )

        solver = self._require()
        pool_kwargs: dict[str, Any] = {"size": max(1, int(pool_size))}
        if isinstance(pool_launch_kwargs, dict):
            pool_kwargs["launch_kwargs"] = dict(pool_launch_kwargs)
        config = ResilientConfig(
            auto_checkpoint=bool(auto_checkpoint),
            auto_rollback=bool(auto_rollback),
            journal_max_ops=max(100, int(journal_max_ops)),
            checkpoint=CheckpointConfig(
                directory=checkpoint_dir,
                keep_last=max(1, int(keep_last)),
                include_data=bool(include_data),
            ),
            pool=PoolConfig(**pool_kwargs),
        )
        resilient = attach_resilient_mode(solver, config, journal_complete=journal_complete)
        if resilient is None:
            raise RuntimeError("resilient mode enabled but solver.resilient is unavailable")

        def record(event: Any) -> None:
            from .serialization import jsonable

            self._resilient_events.append(
                {
                    "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "kind": jsonable(getattr(event, "kind", None)),
                    "message": getattr(event, "message", ""),
                    "path": getattr(event, "path", None),
                    "data": jsonable(getattr(event, "data", {})),
                }
            )

        resilient.on_event(record)

    def _current_case_name(self) -> str | None:
        """Return the live case name/path when Fluent exposes it through Scheme."""
        if self._case_path:
            return self._case_path
        solver = getattr(self, "_solver", None)
        scheme = getattr(solver, "scheme", None)
        evaluator = getattr(scheme, "eval", None)
        if not callable(evaluator):
            return None
        for expression in (
            "(rpgetvar 'case-name)",
            "(rpgetvar 'case-filename)",
            "(get-case-name)",
        ):
            try:
                value = evaluator(expression)
            except Exception:  # noqa: BLE001 - optional diagnostic
                continue
            if isinstance(value, str) and value.strip():
                return value
        return None

    def _parametric_path_guard(self, code: str) -> Any | None:
        """Reject a parametric initialize whose path/case contains ``%``."""
        if "parametric_studies" not in code or "initialize" not in code:
            return None
        from ._paths import fluent_path_error

        if self._case_path and "%" in self._case_path:
            return run_code_error_result(
                error_code="invalid_fluent_path",
                message=(
                    "parametric_studies.initialize inherits the case basename "
                    f"{self._case_path!r}, which contains '%'; Fluent expands it "
                    "as a format specifier. Copy the case to a safe basename and "
                    "reload it before initializing the study."
                ),
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments",
                    hint="copy the case to a safe basename and reload before initializing",
                ),
            )
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return None
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "initialize"
                and "parametric_studies" in ast.unparse(node.func)
            ):
                continue
            for keyword in node.keywords:
                if (
                    keyword.arg == "project_filename"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    error = fluent_path_error(
                        keyword.value.value, role="project_filename"
                    )
                    if error is not None:
                        return run_code_error_result(
                            error_code=error["error_code"],
                            message=error["message"],
                            error_class=error.get("error_class", "precondition"),
                            recovery=error.get("recovery")
                            or recovery_directive("fix_arguments"),
                        )
            current = self._current_case_name()
            if current and "%" in current:
                return run_code_error_result(
                    error_code="invalid_fluent_path",
                    message=(
                        "parametric_studies.initialize inherits the case basename "
                        f"{current!r}, which contains '%'; Fluent expands it as a "
                        "format specifier. Copy the case to a safe basename and "
                        "reload it before initializing the study."
                    ),
                    error_class="precondition",
                    recovery=recovery_directive(
                        "fix_arguments",
                        hint="copy the case to a safe basename and reload before initializing",
                    ),
                )
        return None

    async def run_code(
        self,
        code: str,
        *,
        namespace: dict[str, Any] | None = None,
        filename: str = "<ansys-fluent-mcp>",
    ) -> Any:
        from ansys.fluent.mcp.common.models import RunCodeResult

        violation = contract_error(code)
        if violation is not None:
            return violation
        path_guard = self._parametric_path_guard(code)
        if path_guard is not None:
            return path_guard
        if error := self._lifecycle.busy_error():
            return run_code_error_result(
                error_code="operation_in_progress",
                message=str(error),
                error_class="busy",
                recovery=recovery_directive(
                    "wait",
                    hint="call session_status and wait until state=finished; do not retry yet",
                ),
            )
        async with self._lifecycle.track("run_code") as finish:
            self._call_notes = []
            fence = self._arm_report_transcript_fence(code)
            try:
                result = await super().run_code(code, namespace=namespace, filename=filename)
                if fence is not None and getattr(result, "status", None) == "ok":
                    captured = await fence.flush()
                    if captured:
                        result.stdout = _merge_transcript_capture(
                            getattr(result, "stdout", "") or "",
                            captured,
                        )
            finally:
                if fence is not None:
                    fence.close()
            notes = list(self._call_notes) + contract_warnings(code)
            if notes:
                result.warnings = list(result.warnings or []) + notes
            if getattr(result, "status", None) == "ok":
                error_line = _fluent_error_text(
                    getattr(result, "stdout", ""),
                    getattr(result, "stderr", ""),
                )
                if error_line:
                    err_result = run_code_error_result(
                        error_code="fluent_tui_error",
                        message=error_line,
                        error_class="output",
                        recovery=recovery_directive(
                            "fix_arguments",
                            hint="Fluent reported an error in its output; check the command arguments and transcript before retrying",
                        ),
                        details={"fluent_error": error_line},
                        stdout=getattr(result, "stdout", "") or "",
                        stderr=getattr(result, "stderr", "") or "",
                        return_value=getattr(result, "return_value", None),
                        warnings=list(getattr(result, "warnings", []) or []),
                    )
                    finish(err_result)
                    return err_result
                self._remember_case_path(code)
            finish(result)
            return coerce_run_code_result(result)

    def _remember_case_path(self, code: str) -> None:
        """Track the last literal case path loaded through run_code."""
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"read_case", "read_case_data"}
            ):
                continue
            for keyword in node.keywords:
                if (
                    keyword.arg == "file_name"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    self._case_path = keyword.value.value
                    return

    def _arm_report_transcript_fence(self, code: str) -> _ReportTranscriptFence | None:
        if not any(token in code for token in _TRANSCRIPT_FENCE_TOKENS):
            return None
        if re.search(r"\bwrite_to_file\s*=\s*True\b", code):
            return None
        solver = getattr(self, "_solver", None)
        if solver is None:
            return None
        transcript = getattr(solver, "transcript", None)
        scheme = getattr(solver, "scheme", None)
        if transcript is None or scheme is None:
            return None
        if not (
            callable(getattr(transcript, "register_callback", None))
            and callable(getattr(transcript, "unregister_callback", None))
            and callable(getattr(scheme, "eval", None))
        ):
            return None
        streaming_attr = getattr(transcript, "is_streaming", None)
        try:
            streaming = streaming_attr() if callable(streaming_attr) else bool(streaming_attr)
        except Exception:  # noqa: BLE001
            streaming = False
        if not streaming:
            return None
        fence = _ReportTranscriptFence(transcript, scheme)
        return fence if fence.start() else None

    async def screenshot(self, *, view: str | None = None) -> dict[str, Any]:
        if self._solver is None:
            raise NotConnectedError("PyFluent backend is not connected.")
        view_name = str(view).strip() if view is not None else ""
        if view_name:
            def _apply_view() -> None:
                solver = self._require()
                graphics = getattr(
                    getattr(getattr(solver, "settings", None), "results", None),
                    "graphics",
                    None,
                )
                views = getattr(graphics, "views", None)
                if views is None:
                    raise UpstreamError(
                        "Graphics views API (results.graphics.views) is not available."
                    )
                if view_name.lower() == "default" and callable(
                    getattr(views, "reset_to_default_view", None)
                ):
                    views.reset_to_default_view()
                    return
                restore_view = getattr(views, "restore_view", None)
                if not callable(restore_view):
                    raise UpstreamError(
                        "Graphics restore_view API (results.graphics.views.restore_view) is not available."
                    )
                view_arg = getattr(restore_view, "view_name", None)
                allowed_fn = getattr(view_arg, "allowed_values", None)
                if callable(allowed_fn):
                    allowed = list(allowed_fn() or [])
                    if allowed and view_name not in allowed:
                        raise InvalidArgumentsError(
                            f"Unknown view {view_name!r}; allowed views: {allowed}"
                        )
                restore_view(view_name=view_name)

            await self._run_thread(_apply_view)
        payload = await super().screenshot(view=view)
        if not payload.get("data"):
            raise UpstreamError(
                "Fluent produced an empty screenshot (check graphics driver / active display window)."
            )
        return {**payload, "view_applied": bool(view_name)}

    async def _run_thread(self, function: Any, *args: Any, **kwargs: Any) -> Any:
        self._lifecycle.refuse_if_busy()
        return await super()._run_thread(function, *args, **kwargs)

    async def solver_status(self) -> dict[str, Any]:
        if error := self._lifecycle.busy_error():
            return error_envelope(
                error_code="operation_in_progress",
                message=str(error),
                error_class="busy",
                recovery=recovery_directive(
                    "wait",
                    hint="call session_status and wait until state=finished; do not retry yet",
                ),
                operation=self._lifecycle.running_name(),
            )
        result = await super().solver_status()
        if isinstance(result, dict) and result.get("error_code") is None:
            actual, source = self._actual_iteration()
            result["requested_iterations"] = result.get("iterations")
            result["actual_iteration"] = actual
            result["iteration_source"] = source
        return result

    def _actual_iteration(self) -> tuple[int | None, str]:
        """Read the solver's actual iteration, falling back to the monitor tail."""
        solver = getattr(self, "_solver", None)
        scheme = getattr(solver, "scheme", None)
        evaluator = getattr(scheme, "eval", None)
        if callable(evaluator):
            try:
                value = evaluator("(get-current-iteration)")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return int(value), "scheme"
            except Exception:  # noqa: BLE001 - fallback to monitors
                pass
        manager = getattr(solver, "monitors", None)
        try:
            names = list(manager.get_monitor_set_names() or []) if manager else []
            for name in names:
                x, _ = manager.get_monitor_set_data(name)
                if len(x):
                    return int(x[-1]), "monitor"
        except Exception:  # noqa: BLE001 - status remains unknown
            pass
        return None, "unavailable"

    async def validate_code(self, code: str) -> Any:
        violation = contract_error(code)
        if violation is not None:
            return violation
        advisories = contract_warnings(code)
        if self._lifecycle.busy_error() is not None:
            result = validate_python_source(code, strict=True)
            if result.status != "ok":
                return coerce_run_code_result(result, error_class="validation")
            result.warnings = list(result.warnings or []) + [
                "live path probe skipped because an operation is running",
                *advisories,
            ]
            return result
        result = await self._validate_code_unwarned(code)
        if advisories and getattr(result, "status", None) == "ok":
            result.warnings = list(result.warnings or []) + advisories
        return coerce_run_code_result(result, error_class="validation")

    def prepare_execution_tree(self, tree: ast.AST, solver: Any, namespace: dict[str, Any]) -> Any:
        if not arm_solver_adoption(self, solver) and _calls_attr(tree, "switch_to_solver"):
            return run_code_error_result(
                error_code="solver_switch_unwrapped",
                message=(
                    "switch_to_solver() could not be wrapped, so the returned solver "
                    "would be discarded. The call was not executed."
                ),
                error_class="validation",
                recovery=recovery_directive(
                    "fix_arguments",
                    hint="call switch_to_solver directly or restore the wrappable session",
                ),
            )
        for method_name in _WORKFLOW_METHODS:
            if not self._arm_workflow_reuse(solver, method_name) and _calls_attr(tree, method_name):
                return run_code_error_result(
                    error_code="workflow_unwrapped",
                    message=(
                        f"{method_name}() could not be wrapped, so it would reinitialize "
                        "the open workflow. The call was not executed."
                    ),
                    error_class="validation",
                    recovery=recovery_directive(
                        "fix_arguments",
                        hint="reopen the workflow or avoid reinitializing it",
                    ),
                )
        conflict = workflow_conflict_result(solver, tree)
        if conflict is not None:
            return conflict
        return workflow_reuse_arguments_result(solver, tree) or tree

    def status(self, leaf: str) -> Any:
        from ansys.fluent.mcp.common.models import SessionStatus

        base = super().status(leaf)
        notes = [*base.notes, *self._lifecycle.notes()]
        if is_detached(self):
            notes.append("session_handle=detached; disconnect this handle before connecting again")
        solver_now = getattr(self, "_solver", None)
        if solver_now is not None:
            diag = get_connection_diagnostics(solver_now)
            err_st = diag.get("error_state")
            if err_st:
                notes.append(f"connection_error_state={err_st.get('name')}: {err_st.get('details')}")
            cprops = diag.get("connection_properties")
            if cprops and cprops.get("cortex_pid") is not None:
                notes.append(f"cortex_pid={cprops['cortex_pid']}")
        return SessionStatus(
            leaf=base.leaf,
            connected=base.connected,
            backend=base.backend,
            backend_kind=base.backend_kind,
            endpoint=base.endpoint,
            capabilities=list(getattr(self, "_tool_inventory", None) or base.capabilities),
            notes=notes,
        )

    def _arm_workflow_reuse(self, solver: Any, method_name: str) -> bool:
        return arm_workflow_reuse(self, solver, method_name)

    def _profile_gate(self) -> dict[str, Any] | None:
        manifest_raw = os.getenv("OMP_PYFLUENT_PROFILE_MANIFEST", "").strip().strip('"')
        if not manifest_raw:
            return None
        from ._helpers import profile_manifest_root as _profile_manifest_root, root_key as _root_key

        manifest = Path(manifest_raw)
        bound, error = _profile_manifest_root(manifest)
        if error is not None:
            if isinstance(error, dict) and error.get("error_class"):
                return error
            return error_envelope(
                error_code=str(
                    (error or {}).get("error_code")
                    or "profile_configuration_error"
                ),
                message=str(
                    (error or {}).get("message") or "profile configuration error"
                ),
                error_class="configuration",
                recovery=recovery_directive("fix_arguments"),
            )
        assert bound is not None
        env_root = os.getenv("AWP_ROOT242", "").strip().strip('"')
        if env_root and _root_key(env_root) != _root_key(bound):
            return error_envelope(
                error_code="ansys-root-profile-mismatch",
                message=(
                    "AWP_ROOT242 resolves to a different install than the configured "
                    f"profile source.ansys_root ({bound})"
                ),
                error_class="configuration",
                recovery=recovery_directive(
                    "fix_arguments",
                    hint="align AWP_ROOT242 with the profile manifest or drop one of them",
                ),
            )
        allow = os.getenv("OMP_PYFLUENT_ALLOW_STALE_PROFILE", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        try:
            return connect_gate(
                manifest,
                ansys_root=bound,
                packages=package_versions(),
                allow_stale=allow,
            )
        except Exception as exc:  # noqa: BLE001 - a broken manifest must not be treated as valid
            return error_envelope(
                error_code="profile_unreadable",
                message=f"{type(exc).__name__}: {exc}",
                error_class="configuration",
                recovery=recovery_directive(
                    "fix_arguments",
                    hint="regenerate or repair the profile manifest",
                ),
            )

