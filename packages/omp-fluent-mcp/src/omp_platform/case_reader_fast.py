"""Zero-license millisecond CaseFile + DataFile reader (inspect_case_fast).

Directly uses ``ansys.fluent.core.CaseFile`` and ``DataFile`` (no Fluent
launch, no FileSession subprocess overhead) to inspect precision, dimensions,
surfaces, input/output parameters, bounded rp_vars/config_vars, and (when a
paired ``.dat.h5`` is given) phases, time metadata, and face/cell variables.

Every sub-probe records ``available`` / ``empty`` / ``unsupported`` /
``read_error`` with ``returned_count``, ``truncated`` and (only when known)
``total_count``. A failed probe is never reported as an empty collection:
top-level fields become ``None`` and the call status becomes ``partial``.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable


def _probe(
    state: str,
    *,
    returned_count: int = 0,
    total_count: int | None = None,
    truncated: bool = False,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "state": state,
        "returned_count": returned_count,
        "total_count": total_count,
        "truncated": truncated,
        "error": error,
    }


def _error_text(exc: BaseException) -> str:
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _probe_sequence(
    fetch: Callable[[], Any], *, limit: int | None
) -> tuple[list[str] | None, dict[str, Any]]:
    try:
        raw = fetch()
    except NotImplementedError as exc:
        return None, _probe("unsupported", error=_error_text(exc))
    except Exception as exc:  # noqa: BLE001
        return None, _probe("read_error", error=_error_text(exc))
    if raw is None:
        return None, _probe("unsupported", error="reader returned None")
    try:
        items = [str(item) for item in raw]
    except Exception as exc:  # noqa: BLE001
        return None, _probe("read_error", error=_error_text(exc))
    total = len(items)
    returned = items[:limit] if limit is not None else items
    truncated = limit is not None and total > len(returned)
    state = "empty" if total == 0 else "available"
    return returned, _probe(
        state,
        returned_count=len(returned),
        total_count=total,
        truncated=truncated,
    )


def _probe_mapping(
    fetch: Callable[[], Any], convert: Callable[[Any], dict[str, Any]]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    try:
        raw = fetch()
    except NotImplementedError as exc:
        return None, _probe("unsupported", error=_error_text(exc))
    except Exception as exc:  # noqa: BLE001
        return None, _probe("read_error", error=_error_text(exc))
    if raw is None:
        return None, _probe("unsupported", error="reader returned None")
    try:
        mapped = convert(raw)
    except Exception as exc:  # noqa: BLE001
        return None, _probe("read_error", error=_error_text(exc))
    state = "empty" if not mapped else "available"
    return mapped, _probe(state, returned_count=len(mapped), total_count=len(mapped))


def inspect_case_fast(
    cas_path: str | Path,
    dat_path: str | Path | None = None,
    *,
    max_surfaces: int = 200,
    max_rp_vars: int = 40,
) -> dict[str, Any]:
    """Read Fluent case (and optional data) metadata offline in milliseconds."""
    t0 = time.perf_counter()
    cas = Path(cas_path).expanduser().resolve()
    if not cas.is_file():
        return {
            "status": "error",
            "error_code": "input_missing",
            "message": f"case file not found: {cas}",
        }
    dat: Path | None = None
    if dat_path is not None:
        dat = Path(dat_path).expanduser().resolve()
        if not dat.is_file():
            return {
                "status": "error",
                "error_code": "input_missing",
                "message": f"data file not found: {dat}",
            }

    try:
        from ansys.fluent.core.filereader.case_file import CaseFile
        from ansys.fluent.core.filereader.data_file import DataFile
    except Exception:
        try:
            from ansys.fluent.core import CaseFile, DataFile  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "error",
                "error_code": "reader_unavailable",
                "message": f"PyFluent CaseFile/DataFile unavailable: {exc}",
            }

    try:
        cf = CaseFile(case_file_name=str(cas))
        precision = cf.precision() if callable(getattr(cf, "precision", None)) else None
        dims = cf.num_dimensions() if callable(getattr(cf, "num_dimensions", None)) else None
        probes: dict[str, dict[str, Any]] = {}

        in_params, in_probe = _probe_mapping(
            lambda: cf.input_parameters()
            if callable(getattr(cf, "input_parameters", None))
            else (_ for _ in ()).throw(NotImplementedError("input_parameters unavailable")),
            lambda raw: {p.name: str(p.value) for p in raw or []},
        )
        probes["input_parameters"] = in_probe
        out_params, out_probe = _probe_mapping(
            lambda: cf.output_parameters()
            if callable(getattr(cf, "output_parameters", None))
            else (_ for _ in ()).throw(NotImplementedError("output_parameters unavailable")),
            lambda raw: {p.name: str(getattr(p, "units", "")) for p in raw or []},
        )
        probes["output_parameters"] = out_probe

        def _read_surfaces() -> list[str]:
            if not callable(getattr(cf, "get_mesh", None)):
                raise NotImplementedError("get_mesh unavailable")
            mesh = cf.get_mesh()
            if mesh is None or not callable(getattr(mesh, "get_surface_names", None)):
                raise NotImplementedError("get_surface_names unavailable")
            return mesh.get_surface_names()

        surfaces, surfaces_probe = _probe_sequence(_read_surfaces, limit=max_surfaces)
        probes["surfaces"] = surfaces_probe
        surface_count: int | None
        if surfaces_probe["state"] in {"available", "empty"}:
            surface_count = surfaces_probe["total_count"]
        else:
            surface_count = None

        def _read_rp_vars() -> dict[str, Any]:
            if not callable(getattr(cf, "rp_vars", None)):
                raise NotImplementedError("rp_vars unavailable")
            raw = cf.rp_vars()
            if raw is None:
                raise NotImplementedError("rp_vars returned None")
            if not isinstance(raw, dict):
                raise TypeError(f"rp_vars returned {type(raw).__name__}, expected dict")
            return raw

        rp_raw, rp_probe = _probe_mapping(_read_rp_vars, lambda raw: raw)
        if rp_raw is not None:
            rp_keys_all = sorted(str(key) for key in rp_raw)
            rp_keys = rp_keys_all[:max_rp_vars]
            rp_probe = _probe(
                "empty" if not rp_keys_all else "available",
                returned_count=len(rp_keys),
                total_count=len(rp_keys_all),
                truncated=len(rp_keys_all) > len(rp_keys),
            )
        else:
            rp_keys = None
        probes["rp_vars"] = rp_probe

        result: dict[str, Any] = {
            "status": "ok",
            "reader": "pyfluent.CaseFile+DataFile",
            "case_path": str(cas),
            "precision": precision,
            "num_dimensions": dims,
            "surface_count": surface_count,
            "surfaces": surfaces,
            "input_parameters": in_params,
            "output_parameters": out_params,
            "rp_vars_sample_keys": rp_keys,
            "data_loaded": False,
            "probes": probes,
        }

        if dat is not None:
            df = DataFile(data_file_name=str(dat))
            phases, phases_probe = _probe_sequence(
                lambda: df.get_phases()
                if callable(getattr(df, "get_phases", None))
                else (_ for _ in ()).throw(NotImplementedError("get_phases unavailable")),
                limit=None,
            )
            probes["phases"] = phases_probe
            primary_phase = phases[0] if phases else None
            phase_selection = {
                "primary_phase": primary_phase,
                "selection": "first_available" if primary_phase is not None else "none",
            }
            face_vars: list[str] | None = None
            cell_vars: list[str] | None = None
            if primary_phase is None:
                reason = "primary phase unavailable; phase not assumed"
                probes["face_variables"] = _probe("unsupported", error=reason)
                probes["cell_variables"] = _probe("unsupported", error=reason)
            else:
                face_vars, probes["face_variables"] = _probe_sequence(
                    lambda phase=primary_phase: df.get_face_variables(phase)
                    if callable(getattr(df, "get_face_variables", None))
                    else (_ for _ in ()).throw(
                        NotImplementedError("get_face_variables unavailable")
                    ),
                    limit=100,
                )
                cell_vars, probes["cell_variables"] = _probe_sequence(
                    lambda phase=primary_phase: df.get_cell_variables(phase)
                    if callable(getattr(df, "get_cell_variables", None))
                    else (_ for _ in ()).throw(
                        NotImplementedError("get_cell_variables unavailable")
                    ),
                    limit=100,
                )

            def _read_time_vars() -> dict[str, Any]:
                if not callable(getattr(df, "variables", None)):
                    raise NotImplementedError("variables unavailable")
                raw = df.variables()
                if not isinstance(raw, dict):
                    raise TypeError(f"variables returned {type(raw).__name__}, expected dict")
                return raw

            def _convert_time(raw: dict[str, Any]) -> dict[str, Any]:
                return {
                    key: raw[key]
                    for key in ("flow-time", "solvertime", "time-step")
                    if key in raw
                }

            time_meta, probes["time_metadata"] = _probe_mapping(
                _read_time_vars, _convert_time
            )
            result.update(
                {
                    "data_loaded": True,
                    "data_path": str(dat),
                    "phases": phases,
                    "primary_phase": primary_phase,
                    "phase_selection": phase_selection,
                    "time_metadata": time_meta,
                    "face_variables": face_vars,
                    "cell_variables": cell_vars,
                }
            )

        probe_errors = {
            name: probe["error"]
            for name, probe in probes.items()
            if probe["state"] == "read_error"
        }
        if probe_errors:
            result["status"] = "partial"
            result["warnings"] = [
                f"{name} probe failed: {error}" for name, error in probe_errors.items()
            ]
        result["elapsed_s"] = round(time.perf_counter() - t0, 4)
        return result
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "error",
            "error_code": "case_read_failed",
            "message": f"{type(exc).__name__}: {exc}",
        }
