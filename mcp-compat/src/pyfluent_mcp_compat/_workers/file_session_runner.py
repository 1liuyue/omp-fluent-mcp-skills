"""Bounded offline FileSession inspection worker.

The parent runs this file with ``python file_session_runner.py`` and feeds a
JSON params object on stdin.  The worker prints exactly one marker-tagged JSON
object (see ``_protocol``).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

try:
    from ._protocol import run_worker_main
except ImportError:  # direct file execution
    from _protocol import run_worker_main

from ansys.fluent.core import ScalarFieldDataRequest, VectorFieldDataRequest
from ansys.fluent.core.execution.session.file import FileSession

# Common Fluent display names mapped to FileSession's internal field names.
# Only aliases verified against a live FileSession belong here.
FIELD_ALIASES = {
    "pressure": "SV_P",
    "temperature": "SV_T",
    "density": "SV_DENSITY",
    "velocity": "velocity",
    "mach": "SV_MACH",
    "turbulent-kinetic-energy": "SV_K",
}


def resolve_requested_fields(
    requested: list[str] | None,
    scalar_fields: list[str],
    vector_fields: list[str],
) -> tuple[list[tuple[str, str]], dict[str, str], list[str]]:
    """Resolve display names to FileSession names without inventing fields."""
    resolved: list[tuple[str, str]] = []
    aliases: dict[str, str] = {}
    unknown: list[str] = []
    for name in requested or []:
        if name in scalar_fields or name in vector_fields:
            resolved.append((name, name))
            continue
        target = FIELD_ALIASES.get(name)
        if target and (target in scalar_fields or target in vector_fields):
            resolved.append((name, target))
            aliases[name] = target
        else:
            unknown.append(name)
    return resolved, aliases, unknown


def _safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    if isinstance(value, np.ndarray):
        return [_safe(item) for item in value.reshape(-1)]
    if isinstance(value, np.generic):
        return _safe(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _stats(values: Any) -> dict[str, Any]:
    array = np.asarray(values)
    numeric = array.dtype.kind in "fc"
    finite = array[np.isfinite(array)] if numeric else array
    return {
        "count": int(array.size),
        "finite_count": int(finite.size),
        "nan_count": int(np.isnan(array).sum()) if numeric else 0,
        "inf_count": int(np.isinf(array).sum()) if numeric else 0,
        "min": _safe(float(np.min(finite))) if finite.size else None,
        "max": _safe(float(np.max(finite))) if finite.size else None,
        "mean": _safe(float(np.mean(finite))) if finite.size else None,
    }


def _sample(values: Any, limit: int) -> dict[str, Any]:
    array = np.asarray(values)
    flat = array.reshape(-1)[:limit]
    return {
        "sample": _safe(flat.tolist()),
        "sample_indices": list(range(len(flat))),
        "total": int(array.size),
    }


def _field_result(
    field_data: Any,
    name: str,
    kind: str,
    surfaces: list[str],
    limit: int,
) -> dict[str, Any]:
    request = (
        ScalarFieldDataRequest(surfaces=surfaces, field_name=name)
        if kind == "scalar"
        else VectorFieldDataRequest(surfaces=surfaces, field_name=name)
    )
    data = field_data.get_field_data(request)
    entry: dict[str, Any] = {}
    for key, raw in data.items():
        array = np.asarray(raw)
        if kind == "vector" and array.ndim == 2:
            entry[str(key)] = {
                "shape": list(array.shape),
                "stats": {
                    f"component_{index}": _stats(array[:, index])
                    for index in range(array.shape[1])
                },
                **_sample(array, limit),
            }
        else:
            entry[str(key)] = {
                "shape": list(array.shape),
                "stats": _stats(array),
                **_sample(array, limit),
            }
    return entry


def handler(params: dict[str, Any]) -> dict[str, Any]:
    case_file = str(params["case_file"])
    data_file = params.get("data_file")
    requested_fields = params.get("fields")
    requested_surfaces = params.get("surfaces")
    sample_limit = max(1, min(int(params.get("sample_limit", 4)), 64))
    try:
        if not data_file:
            return {
                "status": "ok",
                "case_file": case_file,
                "data_file": None,
                "data_loaded": False,
                "surfaces": {},
                "scalar_fields": [],
                "vector_fields": [],
                "field_results": {},
                "note": (
                    "case-only inspection: FileSession field metadata requires a "
                    "paired data file; use audit_mesh_h5 for mesh-only metadata"
                ),
            }
        session = FileSession(case_file, data_file) if data_file else FileSession(case_file)
        field_data = session.fields.field_data
        surfaces_info = field_data.surfaces() or {}
        available_surfaces = [str(name) for name in surfaces_info]
        selected_surfaces = (
            list(requested_surfaces) if requested_surfaces else available_surfaces
        )
        unknown_surfaces = [
            name for name in selected_surfaces if name not in available_surfaces
        ]
        if unknown_surfaces:
            return {
                "status": "error",
                "error_code": "unknown_surface",
                "message": "surface names are not present in this case",
                "error_class": "precondition",
                "recovery": {"kind": "fix_arguments"},
                "unknown": unknown_surfaces,
                "available": _safe(available_surfaces[:50]),
                "complete": len(available_surfaces) <= 50,
            }
        scalar_fields = [str(name) for name in (field_data.scalar_fields() or [])]
        vector_fields = [str(name) for name in (field_data.vector_fields() or [])]
        payload: dict[str, Any] = {
            "status": "ok",
            "case_file": case_file,
            "data_file": data_file,
            "data_loaded": bool(data_file),
            "surfaces": {
                name: _safe(surfaces_info[name])
                for name in selected_surfaces
                if name in surfaces_info
            },
            "scalar_fields": _safe(scalar_fields[:200]),
            "vector_fields": _safe(vector_fields[:200]),
            "field_results": {},
        }
        if requested_fields:
            resolved, aliases, unknown = resolve_requested_fields(
                requested_fields, scalar_fields, vector_fields
            )
            if unknown:
                return {
                    "status": "error",
                    "error_code": "unknown_field",
                    "message": "requested field names are not present in this case",
                    "error_class": "precondition",
                    "recovery": {"kind": "fix_arguments"},
                    "unknown": unknown,
                    "available": _safe((scalar_fields + vector_fields)[:50]),
                    "complete": len(scalar_fields + vector_fields) <= 50,
                    "aliases": aliases,
                }
            if not data_file:
                return {
                    "status": "error",
                    "error_code": "field_data_unavailable",
                    "message": "data_file is required to read field values",
                    "error_class": "precondition",
                    "recovery": {"kind": "fix_arguments"},
                }
            payload["field_aliases"] = aliases
            for requested_name, target_name in resolved:
                kind = "scalar" if target_name in scalar_fields else "vector"
                payload["field_results"][requested_name] = {
                    "requested_field": requested_name,
                    "resolved_field": target_name,
                    "kind": kind,
                    "surfaces": _field_result(
                        field_data, target_name, kind, selected_surfaces, sample_limit
                    ),
                }
        return payload
    except Exception as exc:  # noqa: BLE001 - worker reports structured failure
        return {
            "status": "error",
            "error_code": "file_session_failed",
            "message": f"{type(exc).__name__}: {exc}",
            "error_class": "internal",
            "recovery": {"kind": "retry", "retryable": True},
        }


if __name__ == "__main__":
    raise SystemExit(
        run_worker_main(
            handler,
            error_code="file_session_failed",
            error_class="internal",
            recovery_kind="retry",
        )
    )
