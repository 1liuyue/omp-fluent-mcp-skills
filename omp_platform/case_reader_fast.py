"""Zero-license millisecond CaseFile + DataFile reader (inspect_case_fast).

Directly uses ``ansys.fluent.core.CaseFile`` and ``DataFile`` (no Fluent
launch, no FileSession subprocess overhead) to inspect precision, dimensions,
surfaces, input/output parameters, bounded rp_vars/config_vars, and (when a
paired ``.dat.h5`` is given) phases, time metadata, and face/cell variables.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any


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
        in_params = {}
        out_params = {}
        try:
            in_params = {p.name: str(p.value) for p in (cf.input_parameters() or [])}
        except Exception:  # noqa: BLE001
            pass
        try:
            out_params = {p.name: str(getattr(p, "units", "")) for p in (cf.output_parameters() or [])}
        except Exception:  # noqa: BLE001
            pass

        surfaces: list[str] = []
        try:
            mesh = cf.get_mesh()
            if mesh is not None and callable(getattr(mesh, "get_surface_names", None)):
                surfaces = [str(s) for s in (mesh.get_surface_names() or [])][:max_surfaces]
        except Exception:  # noqa: BLE001
            pass

        rp_keys: list[str] = []
        try:
            rp = cf.rp_vars()
            if isinstance(rp, dict):
                rp_keys = sorted(str(k) for k in rp.keys())[:max_rp_vars]
        except Exception:  # noqa: BLE001
            pass

        result: dict[str, Any] = {
            "status": "ok",
            "reader": "pyfluent.CaseFile+DataFile",
            "case_path": str(cas),
            "precision": precision,
            "num_dimensions": dims,
            "surface_count": len(surfaces),
            "surfaces": surfaces,
            "input_parameters": in_params,
            "output_parameters": out_params,
            "rp_vars_sample_keys": rp_keys,
            "data_loaded": False,
        }

        if dat is not None:
            df = DataFile(data_file_name=str(dat))
            phases = list(df.get_phases() or []) if callable(getattr(df, "get_phases", None)) else []
            primary_phase = phases[0] if phases else "phase-1"
            face_vars: list[str] = []
            cell_vars: list[str] = []
            try:
                face_vars = [str(v) for v in (df.get_face_variables(primary_phase) or [])][:100]
            except Exception:  # noqa: BLE001
                pass
            try:
                cell_vars = [str(v) for v in (df.get_cell_variables(primary_phase) or [])][:100]
            except Exception:  # noqa: BLE001
                pass
            time_meta: dict[str, Any] = {}
            try:
                dvars = df.variables()
                if isinstance(dvars, dict):
                    for k in ("flow-time", "solvertime", "time-step"):
                        if k in dvars:
                            time_meta[k] = dvars[k]
            except Exception:  # noqa: BLE001
                pass
            result.update(
                {
                    "data_loaded": True,
                    "data_path": str(dat),
                    "phases": [str(p) for p in phases],
                    "time_metadata": time_meta,
                    "face_variables": face_vars,
                    "cell_variables": cell_vars,
                }
            )

        result["elapsed_s"] = round(time.perf_counter() - t0, 4)
        return result
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "error",
            "error_code": "case_read_failed",
            "message": f"{type(exc).__name__}: {exc}",
        }
