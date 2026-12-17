"""Meshing workflow status, meshing-to-solver switch and parametric study mixin."""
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

from .catalog import choose_catalog_policy
from .contracts import (
    _WORKFLOW_METHODS,
    _calls_attr,
    contract_error,
    contract_violations,
    contract_warnings,
)
from .error_receipt import error_envelope, recovery_directive
from .upstream import arm_solver_adoption, is_detached


def _path_probe_error(exc: BaseException) -> dict[str, Any]:
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "error_code": "path_probe_failed",
        "error_class": "probe",
        "exists": None,
        "is_active": None,
    }


class MeshingParametricMixin:
    async def meshing_status(
        self, *, include_task_state: bool = True, include_children: bool = True
    ) -> dict[str, Any]:
        """Return the open meshing workflow, its tasks (with compound children) and bounded state."""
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
                # Fallback probe raw solver.workflow.TaskObject (e.g. Fault-tolerant initialized via InitializeWorkflow)
                raw_wf = getattr(solver, "workflow", None)
                raw_tasks: list[str] = []
                if raw_wf is not None:
                    task_obj = getattr(raw_wf, "TaskObject", None)
                    if task_obj is not None:
                        try:
                            raw_tasks = [str(k) for k in list(task_obj.keys())[:100]]
                        except Exception:  # noqa: BLE001
                            pass
                return {
                    "status": "ok",
                    "meshing": True,
                    "session_kind": session_kind,
                    "workflow": None,
                    "raw_workflow_tasks": raw_tasks,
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
                    if include_children:
                        sub_children: list[str] = []
                        sub_getter = getattr(task, "children", None)
                        if callable(sub_getter):
                            try:
                                sub_children = [
                                    str(getattr(c, "_name", None) or c)
                                    for c in (sub_getter() or [])[:50]
                                ]
                            except Exception:  # noqa: BLE001
                                pass
                        elif hasattr(task, "TaskList"):
                            try:
                                sub_children = [str(x) for x in (getattr(task, "TaskList")() or [])[:50]]
                            except Exception:  # noqa: BLE001
                                pass
                        if sub_children:
                            entry["children"] = sub_children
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
            return error_envelope(
                error_code="not_meshing_session",
                message=f"session is {session_kind}, not Meshing/PureMeshing",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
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
            return error_envelope(
                error_code="switch_to_solver_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
            )

    async def describe_parametric_study(
        self,
        *,
        study: str | None = None,
        include_inputs: bool = False,
        include_outputs: bool = False,
    ) -> dict[str, Any]:
        """Describe parametric studies, design points and optional input values."""
        from .serialization import jsonable

        solver = self._require()
        root = getattr(getattr(solver, "settings", None), "parametric_studies", None)
        if root is None:
            return error_envelope(
                error_code="parametric_study_unavailable",
                message="settings.parametric_studies is unavailable",
                error_class="unavailable",
                recovery=recovery_directive("none"),
            )

        def run() -> dict[str, Any]:
            names = []
            getter = getattr(root, "get_object_names", None)
            if callable(getter):
                try:
                    names = [str(name) for name in getter() or []]
                except Exception as exc:  # noqa: BLE001 - inactive path
                    return error_envelope(
                        error_code="parametric_study_unavailable",
                        message=f"{type(exc).__name__}: {exc}",
                        error_class="unavailable",
                        recovery=recovery_directive("retry", retryable=True),
                    )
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
                return error_envelope(
                    error_code="parametric_study_unavailable",
                    message="requested parametric study is not present",
                    error_class="precondition",
                    recovery=recovery_directive("fix_arguments"),
                    unknown=unknown,
                    available=jsonable(names, max_items=50),
                    complete=len(names) <= 50,
                )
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
                if include_outputs and design_points is not None:
                    outputs: dict[str, Any] = {}
                    for dp in dp_names:
                        try:
                            point = design_points[dp]
                            out_params = getattr(point, "output_parameters", None)
                            get_state = getattr(out_params, "get_state", None)
                            if callable(get_state):
                                outputs[dp] = jsonable(get_state(), max_items=100)
                        except Exception as exc:  # noqa: BLE001 - per-DP error
                            outputs[dp] = {"error": f"{type(exc).__name__}: {exc}"}
                    entry["output_parameters"] = outputs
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
            return error_envelope(
                error_code="parametric_study_unavailable",
                message=f"{type(exc).__name__}: {exc}",
                error_class="unavailable",
                recovery=recovery_directive("retry", retryable=True),
            )

