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
from .operations import SessionLifecycle
from .profile import connect_gate, package_versions
from .upstream import arm_solver_adoption, attach_operation_guard, is_detached


def _path_probe_error(exc: BaseException) -> dict[str, Any]:
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "error_code": "path_probe_failed",
        "error_class": "probe",
        "exists": None,
        "is_active": None,
    }


class CompatPyFluentBackend(PyFluentBackend):
    """PyFluent backend that labels catalog results with live-version policy."""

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

        if error := self._lifecycle.busy_error():
            return ConnectResult(
                status="error",
                error_code="operation_in_progress",
                backend_kind=self.kind,
                message=str(error),
            )
        gate = self._profile_gate()
        if gate is not None:
            return ConnectResult(**gate)
        async with self._lifecycle.track("connect", cwd=kwargs.get("cwd")) as finish:
            result = await super().connect(**kwargs)
            finish(result)
        if result.status == "ok":
            for key in ("case_file_name", "case_data_file_name"):
                value = kwargs.get(key)
                if isinstance(value, str) and value:
                    self._case_path = value
            if resilient_mode:
                try:
                    await asyncio.to_thread(
                        self._enable_resilient,
                        checkpoint_dir=resilient_checkpoint_dir,
                        keep_last=resilient_keep_last,
                        include_data=resilient_include_data,
                        pool_size=resilient_pool_size,
                    )
                except Exception as exc:  # noqa: BLE001 - fail closed on requested resilient mode
                    await self.disconnect()
                    return ConnectResult(
                        status="error",
                        error_code="resilient_enable_failed",
                        backend_kind=self.kind,
                        message=f"{type(exc).__name__}: {exc}",
                    )
        return result

    def _enable_resilient(
        self,
        *,
        checkpoint_dir: Any,
        keep_last: int,
        include_data: bool,
        pool_size: int,
    ) -> None:
        from ansys.fluent.core.resilient import (
            CheckpointConfig,
            PoolConfig,
            ResilientConfig,
        )
        from ansys.fluent.core.resilient.engine.attach import enable_resilient_mode
        from ansys.fluent.core.resilient.fluent_adapter import FluentAdapter

        solver = self._require()
        config = ResilientConfig(
            checkpoint=CheckpointConfig(
                directory=checkpoint_dir,
                keep_last=max(1, int(keep_last)),
                include_data=bool(include_data),
            ),
            pool=PoolConfig(size=max(1, int(pool_size))),
        )
        enable_resilient_mode(solver, config, adapter=FluentAdapter())
        resilient = getattr(solver, "resilient", None)
        if resilient is None:
            raise RuntimeError("resilient mode enabled but solver.resilient is unavailable")

        def record(event: Any) -> None:
            from .serialization import jsonable

            self._resilient_events.append(
                {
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
            from ansys.fluent.mcp.common.models import RunCodeResult

            return RunCodeResult(
                status="error",
                error_code="invalid_fluent_path",
                message=(
                    "parametric_studies.initialize inherits the case basename "
                    f"{self._case_path!r}, which contains '%'; Fluent expands it "
                    "as a format specifier. Copy the case to a safe basename and "
                    "reload it before initializing the study."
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
                        from ansys.fluent.mcp.common.models import RunCodeResult

                        return RunCodeResult(
                            status="error",
                            error_code=error["error_code"],
                            message=error["message"],
                        )
            current = self._current_case_name()
            if current and "%" in current:
                from ansys.fluent.mcp.common.models import RunCodeResult

                return RunCodeResult(
                    status="error",
                    error_code="invalid_fluent_path",
                    message=(
                        "parametric_studies.initialize inherits the case basename "
                        f"{current!r}, which contains '%'; Fluent expands it as a "
                        "format specifier. Copy the case to a safe basename and "
                        "reload it before initializing the study."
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
            return RunCodeResult(
                status="error",
                error_code="operation_in_progress",
                message=str(error),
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
            finish(result)
            notes = list(self._call_notes) + contract_warnings(code)
            if notes:
                result.warnings = list(result.warnings or []) + notes
            if getattr(result, "status", None) == "ok":
                self._remember_case_path(code)
            return result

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
            return {
                "status": "unavailable",
                "error_code": "operation_in_progress",
                "operation": self._lifecycle.running_name(),
                "message": str(error),
            }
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
                return result
            result.warnings = list(result.warnings or []) + [
                "live path probe skipped because an operation is running",
                *advisories,
            ]
            return result
        result = await self._validate_code_unwarned(code)
        if advisories and getattr(result, "status", None) == "ok":
            result.warnings = list(result.warnings or []) + advisories
        return result

    def prepare_execution_tree(self, tree: ast.AST, solver: Any, namespace: dict[str, Any]) -> Any:
        from ansys.fluent.mcp.common.models import RunCodeResult

        if not arm_solver_adoption(self, solver) and _calls_attr(tree, "switch_to_solver"):
            return RunCodeResult(
                status="error",
                error_code="solver_switch_unwrapped",
                message=(
                    "switch_to_solver() could not be wrapped, so the returned solver "
                    "would be discarded. The call was not executed."
                ),
            )
        for method_name in _WORKFLOW_METHODS:
            if not self._arm_workflow_reuse(solver, method_name) and _calls_attr(tree, method_name):
                return RunCodeResult(
                    status="error",
                    error_code="workflow_unwrapped",
                    message=(
                        f"{method_name}() could not be wrapped, so it would reinitialize "
                        "the open workflow. The call was not executed."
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
            return {
                "status": "error",
                "error_code": str(error.get("error_code") or "profile_configuration_error"),
                "message": str(error.get("message") or "profile configuration error"),
            }
        assert bound is not None
        env_root = os.getenv("AWP_ROOT242", "").strip().strip('"')
        if env_root and _root_key(env_root) != _root_key(bound):
            return {
                "status": "error",
                "error_code": "ansys-root-profile-mismatch",
                "message": (
                    "AWP_ROOT242 resolves to a different install than the configured "
                    f"profile source.ansys_root ({bound})"
                ),
            }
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
            return {
                "status": "error",
                "error_code": "profile_unreadable",
                "message": f"{type(exc).__name__}: {exc}",
            }


    async def probe_path(self, paths: list[str]) -> dict[str, dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        for path in paths:
            try:
                results.update(await super().probe_path([path]))
            except Exception as exc:
                results[path] = {
                    "exists": None,
                    "is_active": None,
                    "is_user_creatable": None,
                    "kind": "unknown",
                    "error_code": "path_probe_failed",
                    "error_class": "probe",
                    "error": f"{type(exc).__name__}: {exc}",
                }
        return results

    async def list_fields(self, *, scope: str = "any") -> dict[str, Any]:
        result = await super().list_fields(scope=scope)
        if result and result.get("fields"):
            annotated = dict(result)
            if "complete" not in annotated:
                annotated["complete"] = False
                annotated["completeness"] = "not-declared-by-upstream"
            if "truncated" not in annotated:
                annotated["truncated"] = None
            return annotated

        solver = getattr(self, "_solver", None)
        fields = getattr(solver, "fields", None)
        field_data = getattr(fields, "field_data", None)

        names: set[str] = set()
        errors: list[dict[str, str]] = []
        for attribute in ("scalar_fields", "vector_fields"):
            getter = getattr(field_data, attribute, None)
            if not callable(getter):
                errors.append(
                    {
                        "getter": attribute,
                        "error_code": "field_getter_unavailable",
                        "error_class": "probe",
                        "error": f"fields.field_data.{attribute} is unavailable",
                    }
                )
                continue
            try:
                values = getter() or []
                names.update(str(value) for value in values)
            except Exception as exc:
                errors.append(
                    {
                        "getter": attribute,
                        "error_code": "field_getter_failed",
                        "error_class": "probe",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        ordered = sorted(names)
        truncated = len(ordered) > 200
        return {
            "fields": ordered[:200],
            "total": len(ordered),
            "truncated": truncated,
            # complete marks that the returned set is the whole
            # enumeration: no getter errors and no payload cut.
            "complete": not errors and not truncated,
            "source": "fields.field_data",
            "scope": scope,
            "errors": errors,
        }

    async def settings_outline(
        self,
        *,
        paths: list[str],
        include_state: bool = False,
        include_print_state: bool = False,
        max_items: int = 200,
    ) -> dict[str, Any]:
        """Describe settings paths with active children/commands and metadata."""
        import io

        from ansys.fluent.core.solver.flobject import (
            Command,
            Group,
            ListObject,
            NamedObject,
            SettingsBase,
        )
        from ansys.fluent.mcp.solve.backends.introspection import resolve_path

        from .serialization import jsonable

        solver = self._require()
        root = solver.settings
        limit = max(1, min(int(max_items), 1000))

        def bounded(values: Any) -> tuple[list[Any], int]:
            items = list(values or [])
            return jsonable(items, max_items=limit), len(items)

        def describe(path: str) -> dict[str, Any]:
            node = resolve_path(root, path)
            if isinstance(node, NamedObject):
                kind = "named_object"
            elif isinstance(node, ListObject):
                kind = "list_object"
            elif isinstance(node, Group):
                kind = "group"
            elif isinstance(node, Command):
                kind = "command"
            elif isinstance(node, SettingsBase):
                kind = "primitive"
            else:
                kind = "unknown"
            entry: dict[str, Any] = {"path": path, "exists": True, "kind": kind}

            exposure = getattr(node, "exposure_level", None)
            entry["exposure_level"] = jsonable(exposure)

            child_names = getattr(node, "child_names", None)
            if callable(child_names):
                child_names = child_names()
            if child_names is None:
                getter = getattr(node, "get_object_names", None)
                if callable(getter):
                    child_names = getter()
            if child_names is not None:
                entry["child_names"], total = bounded(child_names)
                if total > len(entry["child_names"]):
                    entry["child_names_total"] = total
                    entry["child_names_truncated"] = True

            active_children = getattr(node, "get_active_child_names", None)
            if callable(active_children):
                try:
                    entry["active_child_names"], total = bounded(active_children())
                    if total > len(entry["active_child_names"]):
                        entry["active_child_names_total"] = total
                        entry["active_child_names_truncated"] = True
                except Exception as exc:  # noqa: BLE001 - per-path metadata
                    entry["active_child_names_error"] = f"{type(exc).__name__}: {exc}"

            command_names = getattr(node, "command_names", None)
            if callable(command_names):
                command_names = command_names()
            if command_names is not None:
                entry["command_names"], total = bounded(command_names)
                if total > len(entry["command_names"]):
                    entry["command_names_total"] = total
                    entry["command_names_truncated"] = True

            active_commands = getattr(node, "get_active_command_names", None)
            if callable(active_commands):
                try:
                    entry["active_command_names"], total = bounded(active_commands())
                    if total > len(entry["active_command_names"]):
                        entry["active_command_names_total"] = total
                        entry["active_command_names_truncated"] = True
                except Exception as exc:  # noqa: BLE001 - per-path metadata
                    entry["active_command_names_error"] = f"{type(exc).__name__}: {exc}"

            for name in ("is_active", "is_read_only", "default_value", "min", "max"):
                method = getattr(node, name, None)
                if callable(method):
                    try:
                        entry[name] = jsonable(method())
                    except Exception as exc:  # noqa: BLE001 - per-path metadata
                        entry[f"{name}_error"] = f"{type(exc).__name__}: {exc}"

            allowed = getattr(node, "allowed_values", None)
            if callable(allowed):
                try:
                    entry["allowed_values"] = jsonable(allowed(), max_items=limit)
                except Exception as exc:  # noqa: BLE001 - per-path metadata
                    entry["allowed_values_error"] = f"{type(exc).__name__}: {exc}"

            quantity = getattr(node, "as_quantity", None)
            if callable(quantity):
                try:
                    value = quantity()
                    entry["units"] = str(getattr(value, "units", value))
                except Exception as exc:  # noqa: BLE001 - per-path metadata
                    entry["units_error"] = f"{type(exc).__name__}: {exc}"

            if include_state:
                state = getattr(node, "state_with_units", None)
                if callable(state):
                    try:
                        entry["state_with_units"] = jsonable(state(), max_items=limit)
                    except Exception as exc:  # noqa: BLE001 - per-path metadata
                        entry["state_with_units_error"] = f"{type(exc).__name__}: {exc}"

            if include_print_state:
                printer = getattr(node, "print_state", None)
                if callable(printer):
                    buffer = io.StringIO()
                    try:
                        printer(out=buffer)
                        entry["print_state"] = buffer.getvalue()
                    except Exception as exc:  # noqa: BLE001 - per-path metadata
                        entry["print_state_error"] = f"{type(exc).__name__}: {exc}"
            return entry

        def run() -> dict[str, Any]:
            results: dict[str, Any] = {}
            resolved = 0
            for path in paths:
                try:
                    results[path] = describe(path)
                    resolved += 1
                except Exception as exc:  # noqa: BLE001 - isolate one bad path
                    results[path] = {
                        "path": path,
                        "exists": False,
                        "error_code": "path_probe_failed",
                        "error_class": "probe",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
            payload: dict[str, Any] = {
                "status": "ok" if resolved else "error",
                "requested": len(paths),
                "resolved": resolved,
                "results": results,
            }
            if not resolved:
                payload["error_code"] = "path_probe_failed"
                payload["message"] = "no requested settings path resolved"
            return payload

        return await self._run_thread(run)

    async def set_exposure_level(self, *, level: str) -> dict[str, Any]:
        """Set the session-scoped settings exposure level."""
        from ansys.fluent.core import ExposureLevel

        from .serialization import jsonable

        try:
            parsed = ExposureLevel(str(level).strip().lower())
        except ValueError:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": "level must be one of stable, beta, alpha",
            }
        solver = self._require()
        settings = solver.settings
        setter = getattr(settings, "set_exposure_level", None)
        if not callable(setter):
            return {
                "status": "error",
                "error_code": "exposure_level_unsupported",
                "message": "settings.set_exposure_level is not available in this session",
            }

        def apply() -> dict[str, Any]:
            previous = getattr(settings, "_global_exposure_level", None)
            setter(parsed)
            current = getattr(settings, "_global_exposure_level", None)
            return {
                "status": "ok",
                "previous": jsonable(previous),
                "current": jsonable(current),
                "session_only": True,
            }

        async with self._lifecycle.track("set_exposure_level") as finish:
            result = await self._run_thread(apply)
            finish(result)
            return result

    def _serving_session(self) -> Any:
        """Return the session that currently serves settings/fields."""
        solver = self._require()
        from ansys.fluent.core.resilient import is_resilient

        if is_resilient(solver):
            return solver.resilient.active_session
        return solver

    async def get_field_data(
        self,
        *,
        field_name: str,
        surfaces: list[str],
        kind: str = "scalar",
        node_value: bool = False,
        boundary_value: bool = False,
        sample_limit: int = 16,
        include_stats: bool = True,
    ) -> dict[str, Any]:
        """Read one bounded field request without creating or initializing data."""
        from ansys.fluent.core import ScalarFieldDataRequest, VectorFieldDataRequest

        from .serialization import finite_stats, jsonable, sample_rows

        if not surfaces:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": "surfaces must name at least one surface",
            }
        try:
            requested_limit = int(sample_limit)
        except (TypeError, ValueError):
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": "sample_limit must be an integer between 1 and 256",
            }
        if requested_limit < 1 or requested_limit > 256:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": "sample_limit must be between 1 and 256",
            }
        limit = requested_limit
        field_kind = str(kind or "scalar").strip().lower()
        if field_kind not in {"scalar", "vector"}:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": "kind must be scalar or vector",
            }
        from ._resources import field_memory_guard, is_memory_error

        memory_error = field_memory_guard()
        if memory_error is not None:
            return memory_error
        solver = self._serving_session()
        field_data = getattr(getattr(solver, "fields", None), "field_data", None)
        if field_data is None:
            return {
                "status": "error",
                "error_code": "field_data_unavailable",
                "message": "solver.fields.field_data is unavailable",
            }

        def run() -> dict[str, Any]:
            surfaces_info = field_data.surfaces() or {}
            available_surfaces = [str(name) for name in surfaces_info]
            unknown_surfaces = [name for name in surfaces if name not in available_surfaces]
            if unknown_surfaces:
                return {
                    "status": "error",
                    "error_code": "unknown_surface",
                    "message": "surface names are not present in this case",
                    "unknown": unknown_surfaces,
                    "available_surfaces": jsonable(available_surfaces, max_items=50),
                    "complete": len(available_surfaces) <= 50,
                }
            getter = (
                field_data.scalar_fields
                if field_kind == "scalar"
                else field_data.vector_fields
            )
            available_fields = list(getter() or [])
            if field_name not in available_fields:
                return {
                    "status": "error",
                    "error_code": "unknown_field",
                    "message": f"{field_name!r} is not a listed {field_kind} field",
                    "available_fields": jsonable(available_fields, max_items=50),
                    "complete": len(available_fields) <= 50,
                }
            request = (
                ScalarFieldDataRequest(
                    surfaces=surfaces,
                    field_name=field_name,
                    node_value=node_value,
                    boundary_value=boundary_value,
                )
                if field_kind == "scalar"
                else VectorFieldDataRequest(surfaces=surfaces, field_name=field_name)
            )
            data = field_data.get_field_data(request)
            id_to_name: dict[int, str] = {}
            for name, info in surfaces_info.items():
                for surface_id in info.get("surface_id") or []:
                    id_to_name[int(surface_id)] = str(name)
            results: dict[str, Any] = {}
            for key, raw in data.items():
                name = id_to_name.get(key, str(key)) if isinstance(key, int) else str(key)
                array = raw
                shape = list(getattr(array, "shape", ()))
                dtype = str(getattr(array, "dtype", type(array).__name__))
                entry: dict[str, Any] = {
                    "shape": shape,
                    "dtype": dtype,
                    "units": None,
                    "units_source": "not-reported",
                }
                stat_keys = ("finite_count", "nan_count", "inf_count", "min", "max", "mean")
                if field_kind == "vector" and getattr(array, "ndim", 0) == 2:
                    components = {
                        f"component_{index}": finite_stats(array[:, index])
                        for index in range(array.shape[1])
                    }
                    entry["components"] = components
                    entry["component_count"] = len(components)
                    entry["stats"] = components
                    entry["non_finite_count"] = sum(
                        item["nan_count"] + item["inf_count"]
                        for item in components.values()
                    )
                    entry.update(sample_rows(array.tolist(), limit))
                else:
                    stats = finite_stats(array)
                    entry["stats"] = stats
                    entry.update({key: stats[key] for key in stat_keys})
                    entry["non_finite_count"] = stats["nan_count"] + stats["inf_count"]
                    entry.update(sample_rows(array, limit))
                if not include_stats:
                    entry.pop("stats", None)
                    entry.pop("components", None)
                    entry.pop("component_count", None)
                    for key in stat_keys:
                        entry.pop(key, None)
                results[name] = entry
            return {
                "status": "ok",
                "field_name": field_name,
                "kind": field_kind,
                "requested_surfaces": list(surfaces),
                "results": results,
                "source": "fields.field_data",
            }

        try:
            return await self._run_thread(run)
        except Exception as exc:  # noqa: BLE001 - structured tool error
            message = f"{type(exc).__name__}: {exc}"
            if is_memory_error(message):
                return {
                    "status": "error",
                    "error_code": "insufficient_memory",
                    "message": message,
                    "next_step": (
                        "free host memory or use a smaller surface/time set, "
                        "DPF/offline reduction, or a validated run_code export"
                    ),
                }
            return {
                "status": "error",
                "error_code": "field_data_unavailable",
                "message": message,
            }

    async def compute_field_reduction(
        self,
        *,
        operation: str,
        expression: str | None = None,
        condition: str | None = None,
        locations: list[str] | None = None,
        weight: str | None = None,
        units: str | None = None,
    ) -> dict[str, Any]:
        """Run one field reduction with explicit arguments and no implicit defaults."""
        from .serialization import jsonable

        op = str(operation or "").strip()
        allowed = {
            "area",
            "area_average",
            "area_integral",
            "sum",
            "sum_if",
            "minimum",
            "maximum",
            "mass_average",
            "mass_flow_average",
            "volume",
            "count",
            "count_if",
        }
        if op not in allowed:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": f"operation must be one of {sorted(allowed)}",
            }
        if not locations:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": "locations must name at least one location",
            }
        needs_expression = op not in {"area", "volume", "count", "count_if"}
        if needs_expression and not expression:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": f"{op} requires expression",
            }
        allowed_weights = {"Area", "Volume", "Mass", "MassFlowRate", "AbsMassFlowRate"}
        if weight is not None and weight not in allowed_weights:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": f"weight must be one of {sorted(allowed_weights)}",
            }
        if op in {"sum", "sum_if"} and not weight:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": f"{op} requires weight",
            }
        if op == "count_if" and not condition:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": "count_if requires condition",
            }
        solver = self._serving_session()
        reduction = getattr(getattr(solver, "fields", None), "reduction", None)
        method = getattr(reduction, op, None)
        if not callable(method):
            return {
                "status": "error",
                "error_code": "field_reduction_failed",
                "message": f"fields.reduction.{op} is unavailable",
            }

        def run() -> dict[str, Any]:
            kwargs: dict[str, Any] = {"locations": locations}
            if needs_expression:
                kwargs["expression"] = expression
            if op in {"sum", "sum_if"}:
                kwargs["weight"] = weight
            if op in {"sum_if", "count_if"}:
                kwargs["condition"] = condition
            value = method(**kwargs)
            return {
                "status": "ok",
                "operation": op,
                "value": jsonable(value),
                "units": units,
                "units_source": "caller-declared" if units else "not-reported",
                "locations": list(locations),
                "expression": expression,
                "condition": condition,
                "weight": weight,
            }

        try:
            return await self._run_thread(run)
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return {
                "status": "error",
                "error_code": "field_reduction_failed",
                "message": f"{type(exc).__name__}: {exc}",
            }

    async def get_monitors(
        self,
        *,
        monitor_sets: list[str] | None = None,
        tail: int = 50,
        include_residuals: bool = True,
    ) -> dict[str, Any]:
        """Read live monitor data directly, including while a solve is running."""
        from .serialization import finite_stats, jsonable

        solver = self._serving_session()
        manager = getattr(solver, "monitors", None)
        if manager is None:
            return {
                "status": "error",
                "error_code": "monitors_unavailable",
                "message": "solver.monitors is unavailable",
                "reason": "no monitor data; initialize and iterate first",
            }
        limit = max(1, min(int(tail), 500))

        def run() -> dict[str, Any]:
            names = list(manager.get_monitor_set_names() or [])
            if not names:
                return {
                    "status": "error",
                    "error_code": "monitors_unavailable",
                    "message": "no monitor sets are available",
                    "reason": "no monitor data; initialize and iterate first",
                }
            selected = list(monitor_sets) if monitor_sets else list(names)
            if not include_residuals:
                selected = [name for name in selected if name != "residual"]
            unknown = [name for name in selected if name not in names]
            if unknown:
                return {
                    "status": "error",
                    "error_code": "unknown_monitor_set",
                    "message": "monitor set names are not present",
                    "unknown": unknown,
                    "available": jsonable(names, max_items=50),
                    "complete": len(names) <= 50,
                }
            def point_count(name: str) -> int | None:
                frames = getattr(manager, "_data_frames", None)
                if not isinstance(frames, dict):
                    return None
                try:
                    return int(frames[name]["df"].shape[0])
                except Exception:  # noqa: BLE001 - optional internal shortcut
                    return None

            results: dict[str, Any] = {}
            for name in selected:
                points = point_count(name)
                if points is None:
                    x, series = manager.get_monitor_set_data(name)
                    points = len(x)
                    start = max(0, points - limit)
                    x = x[start:]
                    series = {key: values[start:] for key, values in series.items()}
                else:
                    start = max(0, points - limit)
                    try:
                        x, series = manager.get_monitor_set_data(
                            name, start_index=start
                        )
                    except TypeError:
                        full_x, full_series = manager.get_monitor_set_data(name)
                        x = full_x[start:]
                        series = {
                            key: values[start:] for key, values in full_series.items()
                        }
                entry: dict[str, Any] = {
                    "title": manager.get_monitor_set_prop(name, "title"),
                    "xlabel": manager.get_monitor_set_prop(name, "xlabel"),
                    "ylabel": manager.get_monitor_set_prop(name, "ylabel"),
                    "points": points,
                    "returned": len(x),
                    "tail_start_index": start,
                    "x": jsonable(x, max_items=limit),
                    "series": {},
                }
                non_finite = 0
                for series_name, values in series.items():
                    stats = finite_stats(values)
                    non_finite += stats["nan_count"] + stats["inf_count"]
                    entry["series"][series_name] = {
                        "values": jsonable(values, max_items=limit),
                        "last": jsonable(values[-1]) if len(values) else None,
                        "stats": stats,
                    }
                entry["non_finite_count"] = non_finite
                results[name] = entry
            if not results or all(entry["points"] == 0 for entry in results.values()):
                return {
                    "status": "error",
                    "error_code": "monitors_unavailable",
                    "initialized": False,
                    "reason": "no monitor data; initialize and iterate first",
                }
            return {
                "status": "ok",
                "monitor_sets": list(results),
                "results": results,
                "source": "solver.monitors",
            }

        try:
            return await asyncio.to_thread(run)
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return {
                "status": "error",
                "error_code": "monitors_unavailable",
                "message": f"{type(exc).__name__}: {exc}",
            }

    async def interrupt_solver(self, *, reason: str | None = None) -> dict[str, Any]:
        """Interrupt a running solve without waiting behind the operation guard."""
        solver = self._serving_session()
        command = getattr(
            getattr(
                getattr(solver, "settings", None),
                "solution",
                None,
            ),
            "run_calculation",
            None,
        )
        interrupt = getattr(command, "interrupt", None)
        if not callable(interrupt):
            return {
                "status": "error",
                "error_code": "interrupt_unavailable",
                "message": "settings.solution.run_calculation.interrupt is unavailable",
            }
        scheme = getattr(solver, "scheme", None)

        def iteration() -> Any:
            if scheme is None or not callable(getattr(scheme, "eval", None)):
                return None
            try:
                return scheme.eval("(get-current-iteration)")
            except Exception:
                return None

        before = await asyncio.to_thread(iteration)
        try:
            await asyncio.to_thread(interrupt)
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return {
                "status": "error",
                "error_code": "interrupt_failed",
                "message": f"{type(exc).__name__}: {exc}",
                "iteration_before": before,
            }
        after = await asyncio.to_thread(iteration)
        return {
            "status": "ok",
            "interrupted": True,
            "iteration_before": before,
            "iteration_after": after,
            "reason": reason,
        }

    async def capture_snapshot(
        self, *, out_file: str, overwrite: bool = False
    ) -> dict[str, Any]:
        """Capture the current setup into a new case file."""
        from pathlib import Path

        from ansys.fluent.core import CaseSnapshot

        from ._paths import fluent_path_error
        from .serialization import jsonable

        path_error = fluent_path_error(out_file, role="out_file")
        if path_error is not None:
            return path_error
        path = Path(out_file).expanduser()
        if path.exists() and not overwrite:
            return {
                "status": "error",
                "error_code": "snapshot_output_exists",
                "message": f"snapshot output already exists: {path}",
                "out_file": str(path),
            }
        solver = self._require()

        def run() -> dict[str, Any]:
            snapshot = CaseSnapshot.from_session(solver)
            try:
                saved = snapshot.save(path)
                version = jsonable(snapshot.fluent_version)
            finally:
                snapshot.close()
            data = Path(saved).read_bytes()
            return {
                "status": "ok",
                "action": "capture",
                "out_file": str(saved),
                "source": "session",
                "fluent_version": version,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }

        try:
            async with self._lifecycle.track("case_snapshot_capture") as finish:
                result = await self._run_thread(run)
                finish(result)
                return result
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return {
                "status": "error",
                "error_code": "snapshot_failed",
                "message": f"{type(exc).__name__}: {exc}",
            }

    async def apply_snapshot(
        self, *, case_file: str, include_mesh: bool = True
    ) -> dict[str, Any]:
        """Apply a saved case snapshot to the current solver session."""
        from pathlib import Path

        from ansys.fluent.core import CaseSnapshot

        path = Path(case_file).expanduser()
        if not path.is_file():
            return {
                "status": "error",
                "error_code": "input_missing",
                "message": f"snapshot case file does not exist: {path}",
                "case_file": str(path),
            }
        solver = self._require()

        def run() -> dict[str, Any]:
            snapshot = CaseSnapshot.from_file(path)
            try:
                snapshot.apply_to(solver, include_mesh=include_mesh)
            finally:
                snapshot.close()
            return {
                "status": "ok",
                "action": "apply",
                "applied": True,
                "case_file": str(path),
                "include_mesh": bool(include_mesh),
            }

        try:
            async with self._lifecycle.track("case_snapshot_apply") as finish:
                result = await self._run_thread(run)
                finish(result)
                if result.get("status") == "ok":
                    self._case_path = str(path)
                return result
        except ValueError as exc:
            message = str(exc)
            return {
                "status": "error",
                "error_code": (
                    "snapshot_zone_mismatch"
                    if "zone" in message.lower()
                    else "snapshot_incompatible"
                ),
                "message": message,
            }
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return {
                "status": "error",
                "error_code": "snapshot_failed",
                "message": f"{type(exc).__name__}: {exc}",
            }

    async def journal_control(
        self,
        *,
        action: str,
        file_name: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Start, stop or inspect the session Python journal."""
        from pathlib import Path

        from ._paths import fluent_path_error

        solver = self._require()
        verb = str(action or "").strip().lower()
        if verb == "start":
            if not file_name:
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": "start requires file_name",
                }
            path_error = fluent_path_error(file_name, role="file_name")
            if path_error is not None:
                return path_error
            if self._journal_state is not None:
                return {
                    "status": "error",
                    "error_code": "journal_already_active",
                    "message": "a journal is already active",
                    "journal": dict(self._journal_state),
                }
            path = Path(file_name).expanduser()
            if path.exists() and not overwrite:
                return {
                    "status": "error",
                    "error_code": "journal_exists",
                    "message": f"journal file already exists: {path}",
                    "file_name": str(path),
                }

            def start() -> dict[str, Any]:
                solver.journal.start(str(path))
                self._journal_state = {
                    "file_name": str(path),
                    "started_utc": datetime.now(timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                }
                return {"status": "ok", "action": "start", **self._journal_state}

            async with self._lifecycle.track("journal_start") as finish:
                result = await self._run_thread(start)
                finish(result)
                return result
        if verb == "stop":
            if self._journal_state is None:
                return {
                    "status": "error",
                    "error_code": "journal_not_active",
                    "message": "no journal is active",
                }

            def stop() -> dict[str, Any]:
                solver.journal.stop()
                state = dict(self._journal_state or {})
                self._journal_state = None
                path = Path(state.get("file_name", ""))
                if path.is_file():
                    data = path.read_bytes()
                    state.update(
                        {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                    )
                return {"status": "ok", "action": "stop", **state}

            async with self._lifecycle.track("journal_stop") as finish:
                result = await self._run_thread(stop)
                finish(result)
                return result
        if verb == "status":
            state = dict(self._journal_state or {})
            path = Path(state.get("file_name", "")) if state else None
            if path is not None and path.is_file():
                state["size"] = path.stat().st_size
            return {"status": "ok", "action": "status", "active": bool(state), **state}
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "action must be start, stop or status",
        }

    async def resilient_control(
        self,
        *,
        action: str,
        name: str | None = None,
        timeout: float | None = None,
        clear_events: bool = False,
        resync: bool = True,
    ) -> dict[str, Any]:
        """Inspect or control resilient mode on the current solver."""
        from ansys.fluent.core.resilient import is_resilient

        from .serialization import jsonable

        solver = self._require()
        verb = str(action or "").strip().lower()
        if verb == "status":
            if not is_resilient(solver):
                return {
                    "status": "ok",
                    "resilient": False,
                    "hint": (
                        "connect with connect_kwargs={'resilient_mode': True, "
                        "'resilient_pool_size': 1}"
                    ),
                }
            resilient = solver.resilient
            config = resilient.config
            last = resilient.last_outcome
            try:
                journal_ops = len(resilient.journal.to_script())
            except Exception:  # noqa: BLE001 - journal may be unavailable
                journal_ops = None
            return {
                "status": "ok",
                "resilient": True,
                "config": jsonable(config),
                "checkpoints": [item.to_dict() for item in resilient.checkpoints],
                "last_outcome": last.to_dict() if last is not None else None,
                "pool_size": getattr(getattr(config, "pool", None), "size", None),
                "journal_ops": journal_ops,
            }
        if verb == "events":
            events = list(self._resilient_events)
            if clear_events:
                self._resilient_events.clear()
            return {"status": "ok", "events": events, "returned": len(events)}
        if not is_resilient(solver):
            return {
                "status": "error",
                "error_code": "resilient_not_enabled",
                "message": "resilient mode is not enabled on this session",
            }
        resilient = solver.resilient

        def run() -> dict[str, Any]:
            if verb == "checkpoint":
                if not name:
                    return {
                        "status": "error",
                        "error_code": "invalid_arguments",
                        "message": "checkpoint requires name",
                    }
                return {
                    "status": "ok",
                    "action": "checkpoint",
                    "checkpoint": resilient.checkpoint(name).to_dict(),
                }
            if verb == "rollback":
                return {
                    "status": "ok",
                    "action": "rollback",
                    "checkpoint": resilient.rollback(name).to_dict(),
                }
            if verb == "undo":
                return {"status": "ok", "action": "undo", "operation": jsonable(resilient.undo())}
            if verb == "redo":
                return {"status": "ok", "action": "redo", "operation": jsonable(resilient.redo())}
            if verb == "wait_for_standbys":
                in_sync = bool(resilient.wait_for_standbys(timeout))
                resync_info = None
                if not in_sync and resync:
                    checkpoint = resilient.checkpoint("auto-resync")
                    in_sync = bool(resilient.wait_for_standbys(timeout))
                    resync_info = {
                        "checkpoint": checkpoint.to_dict(),
                        "in_sync_after": in_sync,
                    }
                return {
                    "status": "ok",
                    "action": "wait_for_standbys",
                    "in_sync": in_sync,
                    "ready_for_failover": in_sync,
                    "resync": resync_info,
                    "warning": None if in_sync else "standby_out_of_sync",
                }
            if verb == "disable":
                resilient.disable()
                return {"status": "ok", "action": "disable", "resilient": False}
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": (
                    "action must be status, checkpoint, rollback, undo, redo, "
                    "wait_for_standbys, events or disable"
                ),
            }

        try:
            async with self._lifecycle.track(f"resilient_{verb}") as finish:
                result = await self._run_thread(run)
                finish(result)
                return result
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return {
                "status": "error",
                "error_code": "resilient_control_failed",
                "message": f"{type(exc).__name__}: {exc}",
            }

    async def meshing_status(
        self, *, include_task_state: bool = True
    ) -> dict[str, Any]:
        """Return the open meshing workflow, its tasks and bounded task state."""
        from .serialization import jsonable

        solver = self._require()
        session_kind = type(solver).__name__
        if session_kind not in {"Meshing", "PureMeshing"}:
            return {
                "status": "ok",
                "meshing": False,
                "session_kind": session_kind,
            }

        def run() -> dict[str, Any]:
            try:
                workflow = solver.current_workflow
            except Exception as exc:  # noqa: BLE001 - workflow property can fail
                return {
                    "status": "ok",
                    "meshing": True,
                    "session_kind": session_kind,
                    "workflow": None,
                    "workflow_error": f"{type(exc).__name__}: {exc}",
                }
            if workflow is None:
                return {
                    "status": "ok",
                    "meshing": True,
                    "session_kind": session_kind,
                    "workflow": None,
                }
            task_names = []
            getter = getattr(workflow, "task_names", None)
            if callable(getter):
                task_names = [str(name) for name in getter() or []]
            tasks: list[dict[str, Any]] = []
            children = getattr(workflow, "children", None)
            if callable(children):
                for task in children() or []:
                    name = getattr(task, "_name", None) or str(task)
                    entry: dict[str, Any] = {"name": name}
                    if include_task_state:
                        state_getter = getattr(task, "get_state", None)
                        if callable(state_getter):
                            try:
                                entry["state"] = jsonable(
                                    state_getter(), max_items=50, max_depth=3
                                )
                            except Exception as exc:  # noqa: BLE001 - per-task state
                                entry["state_error"] = f"{type(exc).__name__}: {exc}"
                    tasks.append(entry)
            return {
                "status": "ok",
                "meshing": True,
                "session_kind": session_kind,
                "workflow_type": type(workflow).__name__,
                "task_names": task_names,
                "tasks": tasks,
            }

        return await asyncio.to_thread(run)

    async def switch_to_solver(self) -> dict[str, Any]:
        """Switch a meshing session to solver mode and adopt the returned solver."""
        solver = self._require()
        session_kind = type(solver).__name__
        if session_kind not in {"Meshing", "PureMeshing"}:
            return {
                "status": "error",
                "error_code": "not_meshing_session",
                "message": f"session is {session_kind}, not Meshing/PureMeshing",
            }
        from .upstream import arm_solver_adoption

        arm_solver_adoption(self, solver)

        def run() -> dict[str, Any]:
            new = solver.switch_to_solver()
            if new is None:
                raise RuntimeError("switch_to_solver returned None")
            if self._solver is solver:
                self._solver = new
                self._session_kind = "solver_session"
            return {
                "status": "ok",
                "previous_kind": session_kind,
                "session_kind": "solver_session",
                "solver_type": type(new).__name__,
                "endpoint": getattr(self, "endpoint", None),
            }

        try:
            async with self._lifecycle.track("switch_to_solver") as finish:
                result = await self._run_thread(run)
                finish(result)
                return result
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return {
                "status": "error",
                "error_code": "switch_to_solver_failed",
                "message": f"{type(exc).__name__}: {exc}",
            }

    async def describe_parametric_study(
        self, *, study: str | None = None, include_inputs: bool = False
    ) -> dict[str, Any]:
        """Describe parametric studies, design points and optional input values."""
        from .serialization import jsonable

        solver = self._require()
        root = getattr(getattr(solver, "settings", None), "parametric_studies", None)
        if root is None:
            return {
                "status": "error",
                "error_code": "parametric_study_unavailable",
                "message": "settings.parametric_studies is unavailable",
            }

        def run() -> dict[str, Any]:
            names = []
            getter = getattr(root, "get_object_names", None)
            if callable(getter):
                try:
                    names = [str(name) for name in getter() or []]
                except Exception as exc:  # noqa: BLE001 - inactive path
                    return {
                        "status": "error",
                        "error_code": "parametric_study_unavailable",
                        "message": f"{type(exc).__name__}: {exc}",
                    }
            if study is None and not names:
                current_setting = getattr(
                    getattr(solver, "settings", None), "current_parametric_study", None
                )
                current_error = None
                if current_setting is not None:
                    get_state = getattr(current_setting, "get_state", None)
                    if callable(get_state):
                        try:
                            get_state()
                        except Exception as exc:  # noqa: BLE001 - expected before init
                            current_error = f"{type(exc).__name__}: {exc}"
                return {
                    "status": "ok",
                    "initialized": False,
                    "current_parametric_study": None,
                    "current_error": current_error,
                    "studies": {},
                    "source": "settings.parametric_studies",
                    "note": "no parametric study initialized",
                }
            selected = [study] if study else list(names)
            unknown = [name for name in selected if name not in names]
            if unknown:
                return {
                    "status": "error",
                    "error_code": "parametric_study_unavailable",
                    "message": "requested parametric study is not present",
                    "unknown": unknown,
                    "available": jsonable(names, max_items=50),
                    "complete": len(names) <= 50,
                }
            current_setting = getattr(
                getattr(solver, "settings", None), "current_parametric_study", None
            )
            current = None
            current_error = None
            if current_setting is not None:
                get_state = getattr(current_setting, "get_state", None)
                if callable(get_state):
                    try:
                        current = jsonable(get_state())
                    except Exception as exc:  # noqa: BLE001 - keep studies visible
                        current_error = f"{type(exc).__name__}: {exc}"
            studies: dict[str, Any] = {}
            for name in selected:
                item = root[name]
                design_points = getattr(item, "design_points", None)
                dp_names = []
                dp_getter = getattr(design_points, "get_object_names", None)
                if callable(dp_getter):
                    dp_names = [str(dp) for dp in dp_getter() or []]
                current_dp = None
                current_dp_setting = getattr(item, "current_design_point", None)
                if current_dp_setting is not None:
                    get_state = getattr(current_dp_setting, "get_state", None)
                    if callable(get_state):
                        current_dp = jsonable(get_state())
                entry: dict[str, Any] = {
                    "design_points": dp_names,
                    "current_design_point": current_dp,
                }
                if include_inputs and design_points is not None:
                    inputs: dict[str, Any] = {}
                    for dp in dp_names:
                        try:
                            point = design_points[dp]
                            parameters = getattr(point, "input_parameters", None)
                            get_state = getattr(parameters, "get_state", None)
                            if callable(get_state):
                                inputs[dp] = jsonable(get_state(), max_items=100)
                        except Exception as exc:  # noqa: BLE001 - per-DP error
                            inputs[dp] = {"error": f"{type(exc).__name__}: {exc}"}
                    entry["input_parameters"] = inputs
                studies[name] = entry
            return {
                "status": "ok",
                "initialized": bool(names),
                "current_parametric_study": current,
                "current_error": current_error,
                "studies": studies,
                "source": "settings.parametric_studies",
            }

        try:
            return await self._run_thread(run)
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return {
                "status": "error",
                "error_code": "parametric_study_unavailable",
                "message": f"{type(exc).__name__}: {exc}",
            }

    async def get_targeted_context(
        self,
        *,
        paths_to_check: list[str],
        named_object_types: list[str] | None = None,
        instance_state_fetch: list[str] | None = None,
    ) -> dict[str, Any]:
        async def one(path: str) -> dict[str, Any]:
            return await super(CompatPyFluentBackend, self).get_targeted_context(
                paths_to_check=[path],
                named_object_types=named_object_types,
                instance_state_fetch=instance_state_fetch,
            )

        if len(paths_to_check) <= 1:
            try:
                return await super().get_targeted_context(
                    paths_to_check=paths_to_check,
                    named_object_types=named_object_types,
                    instance_state_fetch=instance_state_fetch,
                )
            except Exception as exc:
                if not paths_to_check:
                    raise
                path = paths_to_check[0]
                return {
                    "active_status": {path: None},
                    "path_errors": {path: _path_probe_error(exc)},
                }

        merged: dict[str, Any] = {}
        path_errors: dict[str, dict[str, str]] = {}
        for path in paths_to_check:
            try:
                context = await one(path)
            except Exception as exc:
                merged.setdefault("active_status", {})[path] = None
                path_errors[path] = _path_probe_error(exc)
                continue
            for key, value in context.items():
                if isinstance(value, dict):
                    merged.setdefault(key, {}).update(value)
                elif key not in merged:
                    merged[key] = value
        if path_errors:
            merged["path_errors"] = path_errors
        return merged

    @staticmethod
    def _dynamic_settings_paths(code: str) -> list[str]:
        def render(node: ast.AST) -> str | None:
            if isinstance(node, ast.Name):
                return node.id
            if isinstance(node, ast.Attribute):
                base = render(node.value)
                return f"{base}.{node.attr}" if base else None
            if isinstance(node, ast.Subscript):
                base = render(node.value)
                if base and isinstance(node.slice, ast.Constant):
                    return f'{base}["{node.slice.value}"]'
            return None

        paths: set[str] = set()
        tree = ast.parse(code)
        for node in ast.walk(tree):
            candidate: ast.AST | None = None
            if isinstance(node, ast.Assign):
                candidate = node.targets[0]
            elif isinstance(node, ast.Call):
                candidate = node.func
            if candidate is None:
                continue
            rendered = render(candidate)
            prefix = "solver.settings."
            if not rendered or not rendered.startswith(prefix) or '["' not in rendered:
                continue
            path = rendered[len(prefix):]
            for suffix in (".set_state", ".get_state"):
                if path.endswith(suffix):
                    path = path[: -len(suffix)]
            paths.add(path)
        return sorted(paths)

    async def _validate_code_unwarned(self, code: str):
        result = await super().validate_code(code)
        if result.status != "error" or result.error_code != "unknown_settings_path":
            return result

        if re.search(r"\.(?:get_state|set_state)\b", code):
            class _StripStateOperations(ast.NodeTransformer):
                def visit_Call(self, node: ast.Call) -> ast.AST:
                    node = self.generic_visit(node)
                    if (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr in {"get_state", "set_state"}
                    ):
                        return node.func.value
                    return node

            try:
                normalized = ast.unparse(
                    ast.fix_missing_locations(
                        _StripStateOperations().visit(ast.parse(code))
                    )
                )
            except (SyntaxError, ValueError):
                return result
            normalized_result = await super().validate_code(normalized)
            if normalized_result.status == "ok":
                return normalized_result
            result = normalized_result

        try:
            paths = self._dynamic_settings_paths(code)
        except SyntaxError:
            return result
        if not paths or not self.is_connected():
            return result
        probes = await self.probe_path(paths)
        unresolved = [
            path
            for path in paths
            if not (
                probes.get(path, {}).get("exists")
                and probes[path].get("is_active")
            )
        ]
        value_parents = {
            path: path.removesuffix(".value")
            for path in unresolved
            if path.endswith(".value")
            and probes.get(path, {}).get("exists") is False
        }
        if value_parents:
            parent_probes = await self.probe_path(list(value_parents.values()))
            unresolved = [
                path
                for path in unresolved
                if path not in value_parents
                or not (
                    parent_probes.get(value_parents[path], {}).get("exists")
                    and parent_probes[value_parents[path]].get("is_active")
                )
            ]
        if unresolved:
            return result
        return validate_python_source(code, strict=True)

    def _live_version_key(self) -> str:
        solver = getattr(self, "_solver", None)
        if solver is None:
            return "unknown"
        try:
            value = str(solver.get_fluent_version())
        except Exception:
            return "unknown"
        match = re.search(r"(\d{2})\.(\d)", value)
        if match:
            return f"{match.group(1)}{match.group(2)}"
        release = re.search(r"\b20(\d{2})\s+R(\d)\b", value, flags=re.IGNORECASE)
        return f"{release.group(1)}{release.group(2)}" if release else "unknown"

    async def find_api(
        self,
        query: str,
        *,
        top_k: int = 10,
        kinds: list[str] | None = None,
        under: str | None = None,
    ) -> list[dict[str, Any]]:
        if self._catalog_disabled_after_memory_error:
            raise BackendUnavailableError(
                "Catalog search is disabled after a memory failure; use live probes."
            )
        session_version = self._live_version_key()
        catalog_version = os.getenv("OMP_PYFLUENT_CATALOG_VERSION") or None
        custom_catalog = os.getenv("FLUIDS_MCP_API_OBJECTS_PATH", "").strip()
        exact_external_catalog = bool(
            custom_catalog
            and Path(custom_catalog).is_file()
            and catalog_version
            and catalog_version == session_version
        )
        enabled = os.getenv("OMP_PYFLUENT_ENABLE_MERGED_CATALOG", "").strip().lower()
        if not exact_external_catalog and enabled not in {"1", "true", "yes", "on"}:
            raise BackendUnavailableError(
                "The merged offline catalog is unlabeled and disabled by default; "
                "use live probes, supply a matching versioned external catalog, or "
                "explicitly enable advisory catalog search."
            )
        try:
            hits = await super().find_api(query, top_k=min(top_k, 25), kinds=kinds, under=under)
        except MemoryError as exc:
            self._catalog_disabled_after_memory_error = True
            raise BackendUnavailableError(
                "Catalog search exceeded memory and is disabled for this server; use live probes."
            ) from exc
        session_version = self._live_version_key()
        catalog_version = os.getenv("OMP_PYFLUENT_CATALOG_VERSION") or None
        policy = choose_catalog_policy(
            session_version=session_version,
            catalog_version=catalog_version,
        ).to_dict()
        return [{**hit, "grounding": policy} for hit in hits]
