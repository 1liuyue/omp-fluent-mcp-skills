"""Universal live Fluent 24.2 SP0 verification primitives for arbitrary external meshes and cases.

Works for any Fluent simulation (standard or custom UDF/script) without requiring CaseSpecIR.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
from typing import Any

from omp_platform.meshing import evaluate_mesh_quality
from omp_platform.post.trn_parser import parse_fluent_trn
from omp_platform.store import sha256_file
from .backends.meshing import capture_mesh_check, quality_reports


def native_mesh_check(
    mesh_path: str | Path,
    *,
    dimension: int = 3,
    profile: str = "standard-internal-rans",
    processor_count: int = 1,
    start_timeout: int = 240,
) -> dict[str, Any]:
    """Run native Fluent mesh.check() + mesh.quality() + evaluate_mesh_quality() on any .msh/.cas.h5."""
    src = Path(mesh_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Mesh file not found: {src}")
    if dimension not in (2, 3):
        raise ValueError(f"dimension must be 2 or 3, got {dimension!r}")
    if processor_count < 1:
        raise ValueError(f"processor_count must be >= 1, got {processor_count!r}")
    try:
        import ansys.fluent.core as pf
    except ImportError:
        return {"status": "unavailable", "reason": "pyfluent_not_installed", "mesh_path": str(src)}

    tmp = Path(tempfile.mkdtemp(prefix="omp_mesh_check_"))
    try:
        session = pf.launch_fluent(
            product_version="24.2",
            dimension=dimension,
            precision="double",
            processor_count=processor_count,
            mode="solver",
            ui_mode="no_gui",
            cwd=str(tmp),
            start_timeout=start_timeout,
        )
        try:
            session.settings.file.read_case(file_name=str(src))
            native = capture_mesh_check(session, tmp / "mesh-check.trn")
            metrics = quality_reports(session, tmp)
            metrics["min_cell_volume"] = native["minimum_volume"]
            gate = evaluate_mesh_quality(metrics, profile=profile)
            return {
                "status": "ok",
                "mesh_path": str(src),
                "mesh_sha256": sha256_file(src),
                "dimension": dimension,
                "profile": profile,
                "native_check": native,
                "metrics": metrics,
                "gate": gate,
                "overall_verdict": gate["overall_verdict"],
            }
        finally:
            session.exit()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cold_reopen_check(
    cas_path: str | Path,
    dat_path: str | Path,
    *,
    iterations: int = 5,
    dimension: int = 3,
    processor_count: int = 1,
    start_timeout: int = 240,
) -> dict[str, Any]:
    """Copy case+data to an isolated ASCII temp dir, launch a fresh Fluent process, and run N verification steps."""
    cas = Path(cas_path).resolve()
    dat = Path(dat_path).resolve()
    if not cas.is_file():
        raise FileNotFoundError(f"Case file not found: {cas}")
    if not dat.is_file():
        raise FileNotFoundError(f"Data file not found: {dat}")
    if iterations < 1 or iterations > 200:
        raise ValueError(f"iterations must be in [1, 200], got {iterations!r}")
    try:
        import ansys.fluent.core as pf
    except ImportError:
        return {"status": "unavailable", "reason": "pyfluent_not_installed"}

    tmp = Path(tempfile.mkdtemp(prefix="omp_reopen_"))
    try:
        from omp_platform.store.projections import _fluent_suffix

        cas_copy = tmp / f"reopen{_fluent_suffix(cas, '.cas.h5')}"
        dat_copy = tmp / f"reopen{_fluent_suffix(dat, '.dat.h5')}"
        shutil.copy2(cas, cas_copy)
        shutil.copy2(dat, dat_copy)
        trn_path = tmp / "reopen.trn"
        session = pf.launch_fluent(
            product_version="24.2",
            dimension=dimension,
            precision="double",
            processor_count=processor_count,
            mode="solver",
            ui_mode="no_gui",
            cwd=str(tmp),
            start_timeout=start_timeout,
        )
        try:
            session.settings.file.read_case_data(file_name=str(cas_copy))
            session.transcript.start(file_name=str(trn_path))
            try:
                session.settings.solution.run_calculation.iterate(iter_count=iterations)
            finally:
                session.transcript.stop()
            parsed = parse_fluent_trn(trn_path)
            finite_ok = parsed["non_finite_row_count"] == 0 and not parsed["fatal_signals"]
            last_res = parsed.get("last_coupled_residuals") or {}
            return {
                "status": "ok" if finite_ok else "failed",
                "reloaded": True,
                "finite_ok": finite_ok,
                "iterations_requested": iterations,
                "cas_sha256": sha256_file(cas),
                "dat_sha256": sha256_file(dat),
                "residual_summary": {
                    "rows": parsed["residual_row_count"],
                    "last_iteration": last_res.get("iter"),
                    "last_residuals": last_res.get("values"),
                    "non_finite_row_count": parsed["non_finite_row_count"],
                    "fatal_signals": parsed["fatal_signals"],
                },
            }
        finally:
            session.exit()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
