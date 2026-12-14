"""Live field-data, field-reduction, monitor tail and solver interrupt mixin."""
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


class FieldMonitorMixin:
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
            return error_envelope(
                error_code="invalid_arguments",
                message="surfaces must name at least one surface",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        try:
            requested_limit = int(sample_limit)
        except (TypeError, ValueError):
            return error_envelope(
                error_code="invalid_arguments",
                message="sample_limit must be an integer between 1 and 256",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        if requested_limit < 1 or requested_limit > 256:
            return error_envelope(
                error_code="invalid_arguments",
                message="sample_limit must be between 1 and 256",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        limit = requested_limit
        field_kind = str(kind or "scalar").strip().lower()
        if field_kind not in {"scalar", "vector"}:
            return error_envelope(
                error_code="invalid_arguments",
                message="kind must be scalar or vector",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        from ._resources import field_memory_guard, is_memory_error

        memory_error = field_memory_guard()
        if memory_error is not None:
            return memory_error
        solver = self._serving_session()
        field_data = getattr(getattr(solver, "fields", None), "field_data", None)
        if field_data is None:
            return error_envelope(
                error_code="field_data_unavailable",
                message="solver.fields.field_data is unavailable",
                error_class="unavailable",
                recovery=recovery_directive("reconnect", retryable=True),
            )

        def run() -> dict[str, Any]:
            surfaces_info = field_data.surfaces() or {}
            available_surfaces = [str(name) for name in surfaces_info]
            unknown_surfaces = [name for name in surfaces if name not in available_surfaces]
            if unknown_surfaces:
                return error_envelope(
                    error_code="unknown_surface",
                    message="surface names are not present in this case",
                    error_class="precondition",
                    recovery=recovery_directive("fix_arguments"),
                    unknown=unknown_surfaces,
                    available_surfaces=jsonable(available_surfaces, max_items=50),
                    complete=len(available_surfaces) <= 50,
                )
            getter = (
                field_data.scalar_fields
                if field_kind == "scalar"
                else field_data.vector_fields
            )
            available_fields = list(getter() or [])
            if field_name not in available_fields:
                return error_envelope(
                    error_code="unknown_field",
                    message=f"{field_name!r} is not a listed {field_kind} field",
                    error_class="precondition",
                    recovery=recovery_directive("fix_arguments"),
                    available_fields=jsonable(available_fields, max_items=50),
                    complete=len(available_fields) <= 50,
                )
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
                next_step = (
                    "free host memory or use a smaller surface/time set, "
                    "DPF/offline reduction, or a validated run_code export"
                )
                return error_envelope(
                    error_code="insufficient_memory",
                    message=message,
                    error_class="unavailable",
                    recovery=recovery_directive("retry", retryable=True, hint=next_step),
                    next_step=next_step,
                )
            return error_envelope(
                error_code="field_data_unavailable",
                message=message,
                error_class="unavailable",
                recovery=recovery_directive("retry", retryable=True),
            )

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
            "mass_flow_integral",
            "volume",
            "volume_average",
            "volume_integral",
            "force",
            "pressure_force",
            "viscous_force",
            "moment",
            "centroid",
            "count",
            "count_if",
        }
        if op not in allowed:
            return error_envelope(
                error_code="invalid_arguments",
                message=f"operation must be one of {sorted(allowed)}",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        if not locations:
            return error_envelope(
                error_code="invalid_arguments",
                message="locations must name at least one location",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        needs_expression = op not in {
            "area",
            "volume",
            "count",
            "count_if",
            "force",
            "pressure_force",
            "viscous_force",
            "moment",
            "centroid",
        }
        if needs_expression and not expression:
            return error_envelope(
                error_code="invalid_arguments",
                message=f"{op} requires expression",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        allowed_weights = {"Area", "Volume", "Mass", "MassFlowRate", "AbsMassFlowRate"}
        if weight is not None and weight not in allowed_weights:
            return error_envelope(
                error_code="invalid_arguments",
                message=f"weight must be one of {sorted(allowed_weights)}",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        if op in {"sum", "sum_if"} and not weight:
            return error_envelope(
                error_code="invalid_arguments",
                message=f"{op} requires weight",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        if op == "count_if" and not condition:
            return error_envelope(
                error_code="invalid_arguments",
                message="count_if requires condition",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        solver = self._serving_session()
        reduction = getattr(getattr(solver, "fields", None), "reduction", None)
        method = getattr(reduction, op, None)
        if not callable(method):
            return error_envelope(
                error_code="field_reduction_failed",
                message=f"fields.reduction.{op} is unavailable",
                error_class="unavailable",
                recovery=recovery_directive("none"),
            )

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
            return error_envelope(
                error_code="field_reduction_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
            )

    async def patch_solution_variable(
        self,
        *,
        zone_name: str,
        variable_name: str,
        values: list[float],
        domain_name: str = "mixture",
        verify_readback: bool = True,
    ) -> dict[str, Any]:
        """Controlled SVAR memory injection via solution_variable_data.set_data() with readback proof."""
        import numpy as np

        solver = self._require()
        if not zone_name or not variable_name or not values:
            return error_envelope(
                error_code="invalid_arguments",
                message="zone_name, variable_name, and non-empty values are required",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        arr = np.asarray(values, dtype=np.float64)
        if not np.all(np.isfinite(arr)):
            return error_envelope(
                error_code="result_not_finite",
                message="values must contain only finite numbers",
                error_class="integrity",
                recovery=recovery_directive("fix_arguments"),
            )

        def run() -> dict[str, Any]:
            sv_data = solver.fields.solution_variable_data
            sv_data.set_data(
                variable_name=variable_name,
                domain_name=domain_name,
                zone_names_to_data={zone_name: arr},
            )
            max_abs_diff = None
            if verify_readback:
                readback = sv_data.get_data(
                    variable_name=variable_name,
                    zone_names=[zone_name],
                    domain_name=domain_name,
                )
                rb_arr = np.asarray(readback[zone_name], dtype=np.float64).ravel()
                if rb_arr.size == arr.size:
                    max_abs_diff = float(np.max(np.abs(rb_arr - arr.ravel())))
            return {
                "status": "ok",
                "zone_name": zone_name,
                "domain_name": domain_name,
                "variable_name": variable_name,
                "count": int(arr.size),
                "verified_readback": bool(verify_readback),
                "max_abs_diff": max_abs_diff,
            }

        try:
            return await self._run_thread(run)
        except Exception as exc:  # noqa: BLE001
            return error_envelope(
                error_code="svar_patch_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
            )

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
            return error_envelope(
                error_code="monitors_unavailable",
                message="solver.monitors is unavailable",
                error_class="unavailable",
                recovery=recovery_directive("retry", retryable=True),
                reason="no monitor data; initialize and iterate first",
            )
        limit = max(1, min(int(tail), 500))

        def run() -> dict[str, Any]:
            names = list(manager.get_monitor_set_names() or [])
            if not names:
                return error_envelope(
                    error_code="monitors_unavailable",
                    message="no monitor sets are available",
                    error_class="unavailable",
                    recovery=recovery_directive("retry", retryable=True),
                    reason="no monitor data; initialize and iterate first",
                )
            selected = list(monitor_sets) if monitor_sets else list(names)
            if not include_residuals:
                selected = [name for name in selected if name != "residual"]
            unknown = [name for name in selected if name not in names]
            if unknown:
                return error_envelope(
                    error_code="unknown_monitor_set",
                    message="monitor set names are not present",
                    error_class="precondition",
                    recovery=recovery_directive("fix_arguments"),
                    unknown=unknown,
                    available=jsonable(names, max_items=50),
                    complete=len(names) <= 50,
                )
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
                return error_envelope(
                    error_code="monitors_unavailable",
                    message="no monitor data is available",
                    error_class="unavailable",
                    recovery=recovery_directive("retry", retryable=True),
                    initialized=False,
                    reason="no monitor data; initialize and iterate first",
                )
            return {
                "status": "ok",
                "monitor_sets": list(results),
                "results": results,
                "source": "solver.monitors",
            }

        try:
            return await asyncio.to_thread(run)
        except Exception as exc:  # noqa: BLE001 - structured tool error
            return error_envelope(
                error_code="monitors_unavailable",
                message=f"{type(exc).__name__}: {exc}",
                error_class="unavailable",
                recovery=recovery_directive("retry", retryable=True),
            )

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
            return error_envelope(
                error_code="interrupt_unavailable",
                message="settings.solution.run_calculation.interrupt is unavailable",
                error_class="unavailable",
                recovery=recovery_directive("none"),
            )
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
            return error_envelope(
                error_code="interrupt_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
                iteration_before=before,
            )
        after = await asyncio.to_thread(iteration)
        return {
            "status": "ok",
            "interrupted": True,
            "iteration_before": before,
            "iteration_after": after,
            "reason": reason,
        }

