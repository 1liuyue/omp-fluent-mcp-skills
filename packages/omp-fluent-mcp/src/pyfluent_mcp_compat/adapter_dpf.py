"""DPF probe adapter — offline CFF case/data inspection via DPF InProcessServer."""
from __future__ import annotations

import asyncio
import math
import os
from pathlib import Path
from typing import Any

from ._adapter_base import (
    DPF_INTERPRETER_ENV,
    _cff_stem,
    _child_error,
    _cleanup_error,
    _validate_out_dir,
    resolve_interpreter,
    run_child_module_file,
)
from .error_receipt import error_envelope, recovery_directive

_DPF_QUANTITIES = ("field-stats", "surface-flux")
_DPF_TIMEOUT = 900.0
_DPF_RUNNER_FILE = Path(__file__).resolve().parent / "_workers" / "dpf_runner.py"


async def dpf_probe_results_tool(
    backend: Any,
    *,
    cas: str,
    dat: str,
    surface: str | None = None,
    field: str = "velocity-magnitude",
    quantity: str = "field-stats",
    phase: int | None = None,
    time_set: int | None = None,
    out_dir: str | None = None,
) -> dict[str, Any]:
    """Offline DPF probe of a paired CFF case/data set."""
    del backend
    quantity_key = str(quantity).strip().lower().replace("_", "-")
    if quantity_key not in _DPF_QUANTITIES:
        return error_envelope(
            error_code="invalid_arguments",
            message=(
                f"quantity must be one of {list(_DPF_QUANTITIES)}; got {quantity!r}"
            ),
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
            argument="quantity",
            allowed_values=list(_DPF_QUANTITIES),
        )
    if quantity_key == "surface-flux" and not (surface or "").strip():
        return error_envelope(
            error_code="invalid_arguments",
            message=(
                "quantity='surface-flux' integrates one named face zone; pass surface"
            ),
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
            argument="surface",
        )
    cas_path = Path(cas).expanduser()
    dat_path = Path(dat).expanduser()
    for label, path in (("cas", cas_path), ("dat", dat_path)):
        if not path.is_file():
            return error_envelope(
                error_code="input_missing",
                message=f"{label} file does not exist: {path}",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
                argument=label,
            )
    if _cff_stem(cas_path) is None or _cff_stem(dat_path) is None:
        return error_envelope(
            error_code="invalid_arguments",
            message=(
                "DPF probes require the CFF pair (.cas.h5 / .dat.h5) that the "
                "verified v242 route reads"
            ),
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
            arguments=["cas", "dat"],
        )
    cas_stem = _cff_stem(cas_path)
    dat_stem = _cff_stem(dat_path)
    if cas_stem != dat_stem:
        return error_envelope(
            error_code="input_mismatch",
            message=f"cas/dat are not a pair: {cas_path.name} vs {dat_path.name}",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
            cas_stem=cas_stem,
            dat_stem=dat_stem,
        )

    ansys_root = os.environ.get("AWP_ROOT242", "").strip().strip('"')
    if not ansys_root:
        return error_envelope(
            error_code="environment_not_configured",
            message=(
                "AWP_ROOT242 is not set; the DPF probe pins the InProcessServer "
                "to an explicit v242 installation."
            ),
            error_class="configuration",
            recovery=recovery_directive("fix_arguments"),
            environment_variables=["AWP_ROOT242"],
        )

    interpreter_path, error = resolve_interpreter(DPF_INTERPRETER_ENV)
    if error is not None:
        return error

    resolved_out, error = _validate_out_dir(out_dir)
    if error is not None:
        return error

    params = {
        "cas": str(cas_path.resolve()),
        "dat": str(dat_path.resolve()),
        "surface": surface,
        "field": field,
        "quantity": quantity_key,
        "phase": phase,
        "time_set": time_set,
        "ansys_path": ansys_root,
        "out_dir": str(resolved_out) if resolved_out else None,
    }
    payload, error, interpreter = await asyncio.to_thread(
        run_child_module_file,
        interpreter_env=DPF_INTERPRETER_ENV,
        worker_file=_DPF_RUNNER_FILE,
        params=params,
        timeout=_DPF_TIMEOUT,
        extra_env={"AWP_ROOT242": ansys_root},
        interpreter=interpreter_path,
    )
    if error is not None:
        return error
    assert payload is not None
    if payload.get("error"):
        return _child_error(payload, interpreter)

    cleanup = payload.get("cleanup") or {}
    if cleanup.get("ok") is not True:
        return _cleanup_error("dpf_probe_results", cleanup, interpreter, payload)
    if payload.get("inputs_unchanged") is not True:
        return error_envelope(
            error_code="input_modified",
            message="the source case/data stats changed during the probe",
            error_class="integrity",
            recovery=recovery_directive(
                "fix_arguments",
                hint="verify no other process writes the source case/data and retry",
            ),
            interpreter=interpreter,
            inputs_before=payload.get("inputs_before"),
            inputs_after=payload.get("inputs_after"),
        )

    flux = payload.get("flux")
    if quantity_key == "surface-flux":
        total = (flux or {}).get("total_kg_s")
        if not isinstance(total, (int, float)) or isinstance(total, bool):
            return error_envelope(
                error_code="result_incomplete",
                message=(
                    "quantity='surface-flux' was requested but the child returned "
                    "no numeric zone total"
                ),
                error_class="integrity",
                recovery=recovery_directive("retry", retryable=True),
                interpreter=interpreter,
                flux=flux,
            )
        if not math.isfinite(float(total)):
            return error_envelope(
                error_code="result_not_finite",
                message=(
                    "quantity='surface-flux' returned a non-finite zone total: "
                    f"{total!r}"
                ),
                error_class="integrity",
                recovery=recovery_directive("fix_arguments"),
                interpreter=interpreter,
                flux=flux,
            )

    result: dict[str, Any] = {
        "status": "ok",
        "tool": "dpf_probe_results",
        "quantity": quantity_key,
        "provenance": (
            "host-side child process; DPF InProcessServer pinned to AWP_ROOT242; "
            "no Fluent session was launched"
        ),
        "interpreter": interpreter,
        "ansys_path": ansys_root,
        "packages": payload.get("packages"),
        "inputs": {
            "cas": payload.get("inputs_before", {}).get("cas"),
            "dat": payload.get("inputs_before", {}).get("dat"),
            "stem": cas_stem,
            "unchanged": payload.get("inputs_unchanged"),
        },
        "server": payload.get("server"),
        "result_info": payload.get("result_info"),
        "mesh_info": payload.get("mesh_info"),
        "time": payload.get("time"),
        "sample": payload.get("sample") or None,
        "cleanup": {
            **cleanup,
            "child_returncode": payload.get("_child_returncode"),
        },
        "warnings": payload.get("warnings", []),
        "wrote_files": bool(payload.get("wrote_files")),
    }
    if flux is not None:
        result["flux"] = flux
    if payload.get("report_path"):
        result["report_path"] = payload["report_path"]
    return result
