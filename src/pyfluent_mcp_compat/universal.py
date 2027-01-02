"""Universal live Fluent 24.2 SP0 verification primitives for arbitrary external meshes and cases.

Works for any Fluent simulation (standard or custom UDF/script) without requiring CaseSpecIR.
"""
from __future__ import annotations

import math
from pathlib import Path
import re
import shutil
import tempfile
import time
import warnings
from typing import Any

from omp_platform.meshing import evaluate_mesh_quality
from omp_platform.post.trn_parser import parse_fluent_trn
from omp_platform.store import sha256_file
from omp_platform.verdicts import Verdict
from .backends.lifecycle import SessionLifetime
from .backends.meshing import capture_mesh_check, native_bounds, quality_reports


def _release_scratch(root):
    """Windows may retain a transcript handle briefly after the Fluent exit RPC."""
    if (root.parent.resolve() != Path(tempfile.gettempdir()).resolve()
            or not root.name.startswith(("omp_mesh_check_", "omp_reopen_"))):
        raise ValueError("unexpected_scratch_path")
    for delay in (0., .1, .25, .5, 1., 2., 3.):
        if delay:
            time.sleep(delay)
        try:
            if root.resolve() != root.parent.resolve()/root.name or root.is_symlink():
                raise ValueError("redirected_scratch_path")
            shutil.rmtree(root)
            return
        except OSError:
            if not root.exists():
                return
    warnings.warn("Fluent scratch cleanup pending: " + root.name, ResourceWarning, stacklevel=2)


def _run_solver(launch, check, tmp, dimension, processor_count, start_timeout, *, mesh_receipt=False, **options):
    life = SessionLifetime()
    try:
        session = life.launch(launch, product_version="24.2", dimension=dimension, precision="double",
                              processor_count=processor_count, mode="solver", ui_mode="no_gui",
                              cwd=str(tmp), start_timeout=start_timeout, **options)
    except Exception as exc:
        # The SDK may include credentials, commands or server-info paths in diagnostics.
        return dict(status="unavailable", reason="fluent_launch_failed", error_type=type(exc).__name__,
                    overall_verdict=Verdict.UNKNOWN.value)
    try:
        result = check(session)
    except Exception as exc:
        result = dict(status="blocked", reason="native_check_failed", error_type=type(exc).__name__,
                      overall_verdict=Verdict.UNKNOWN.value)
    finally:
        try:
            closure = life.close(session, wait=15)
        except Exception:
            if not mesh_receipt:
                raise
            raise RuntimeError("owned_mesh_exit_unconfirmed") from None
    if not closure["exited"] or not closure["exit_acknowledged"]:
        return dict(status="blocked", overall_verdict=Verdict.UNKNOWN.value,
                    reason="external_exit_unverified" if not closure["exited"] else "exit_not_acknowledged",
                    process_state=closure["process_state"])
    if mesh_receipt:
        from .backends.meshing import close_receipt
        result["closure"] = close_receipt(life, closure)
    return result


def reopen_mesh_only(path, expected, root, guard, timeout):
    """A fresh disposable solver reads a pinned Case. No data, setup, initialization or solve."""
    import ansys.fluent.core as pf
    from .backends import PyFluentBackend
    from .backends.meshing import observe_volume

    def check(session):
        guard()
        host = expected["host"]
        if (session.health_check.is_serving is not True or session.get_fluent_version().value != host["product_version"]
                or str(session.application_runtime.get_build_info().build_id) != host["build_id"]
                or sha256_file(path) != expected["mesh_sha256"]):
            raise ValueError("cold_input_changed")
        session.settings.file.read_case(file_name=str(path))
        guard()
        native = capture_mesh_check(session, root/"native-check.trn")
        metrics = quality_reports(session, root, guard=guard)
        guard()
        topology = PyFluentBackend._read_zone_topology(session, fluid_only=True)
        volume, inventory = observe_volume(session, root)
        guard()
        if sha256_file(path) != expected["mesh_sha256"]:
            raise ValueError("cold_input_changed")
        return dict(status="ok", native_check=native, native_quality=metrics, topology=topology,
                    native_volume=volume, inventory=inventory, host=host, mesh_sha256=expected["mesh_sha256"],
                    initialized=False, iterations=0)

    with tempfile.TemporaryDirectory(prefix="omp_reopen_", ignore_cleanup_errors=True) as home:
        return _run_solver(pf.launch_fluent, check, Path(home), 3, 1, min(timeout, 180),
                           mesh_receipt=True, start_transcript=False)


def _mesh_inventory(session, transcript):
    text = transcript.read_text(encoding="ascii", errors="replace")
    values = re.findall(r"^\s*total volume\s*\(m\^?3\):\s*(\S+)", text, re.I | re.M)
    if len(values) != 1 or not 0 < float(values[0]) < math.inf:
        raise ValueError("invalid_native_total_volume")
    info = session.fields.solution_variable_info.get_zones_info()
    cells, faces = {}, {}
    for name in info.zone_names:
        zone = info[name]
        counts = [p.count for p in zone.partitions_info]
        if (not name or name in cells or name in faces or type(zone.is_cell_thread) is not bool
                or any(type(n) is not int or n < 0 for n in counts) or sum(counts) <= 0):
            raise ValueError("invalid_native_zone_counts")
        target = cells if zone.is_cell_thread else faces
        target[name] = dict(count=sum(counts), partitions=counts, kind=zone.zone_type)
    if not cells or not faces:
        raise ValueError("incomplete_native_zones")
    return dict(bounds_m=native_bounds(text, 3).tolist(), total_volume_m3=float(values[0]),
                cells=cells, faces=faces)


def native_mesh_check(
    mesh_path: str | Path,
    *,
    dimension: int = 3,
    profile: str = "internal-steady-rans",
    processor_count: int = 1,
    start_timeout: int = 240,
    inventory: bool = False,
) -> dict[str, Any]:
    """Run native Fluent mesh.check() + mesh.quality() + evaluate_mesh_quality() on any .msh/.cas.h5."""
    src = Path(mesh_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Mesh file not found: {src}")
    if dimension not in (2, 3):
        raise ValueError(f"dimension must be 2 or 3, got {dimension!r}")
    if inventory and dimension != 3:
        raise ValueError("inventory_requires_3d")
    if processor_count < 1:
        raise ValueError(f"processor_count must be >= 1, got {processor_count!r}")
    try:
        import ansys.fluent.core as pf
    except ImportError:
        return {"status": "unavailable", "reason": "pyfluent_not_installed", "mesh_path": str(src)}

    original_sha256 = sha256_file(src)
    tmp = Path(tempfile.mkdtemp(prefix="omp_mesh_check_"))
    try:
        def check(session):
            session.settings.file.read_case(file_name=str(src))
            native = capture_mesh_check(session, tmp / "mesh-check.trn")
            metrics = quality_reports(session, tmp)
            if inventory:
                try:
                    native["inventory"] = _mesh_inventory(session, tmp / "mesh-check.trn")
                except Exception as exc:
                    return dict(status="blocked", reason="native_inventory_unavailable",
                                error_type=type(exc).__name__, overall_verdict=Verdict.UNKNOWN.value,
                                mesh_sha256=original_sha256)
            metrics["min_cell_volume"] = native["minimum_volume"]
            gate = evaluate_mesh_quality(metrics, profile=profile)
            if not src.is_file() or sha256_file(src) != original_sha256:
                return dict(status="blocked", reason="mesh_changed_during_check", overall_verdict=Verdict.UNKNOWN.value)
            return {
                "status": "ok",
                "mesh_path": str(src),
                "mesh_sha256": original_sha256,
                "dimension": dimension,
                "profile": profile,
                "requested_cores": processor_count,
                "native_check": native,
                "metrics": metrics,
                "gate": gate,
                "overall_verdict": gate["overall_verdict"],
            }

        result = _run_solver(pf.launch_fluent, check, tmp, dimension, processor_count, start_timeout)
        if result.get("reason") == "fluent_launch_failed":
            result["mesh_sha256"] = original_sha256
        return result
    finally:
        _release_scratch(tmp)


def _fluid_inventory_check(session):
    from .backends.transient_runner import _inventory

    setup = session.settings.setup
    zones = sorted(setup.cell_zone_conditions.fluid.get_object_names())
    energy = setup.models.energy.enabled.get_state()
    if type(energy) is not bool:
        raise ValueError("missing_energy_model_state")
    values = _inventory(session, {"regions": zones, "physics": {"energy": energy}}, cross_check=True)
    complete = {"volume_m3", "mass_kg"} <= values.keys()
    if energy:
        complete = (complete and {"energy_j", "enthalpy_j", "pressure_volume_j"} <= values.keys()
                    and math.isclose(values["energy_j"], values["enthalpy_j"] - values["pressure_volume_j"],
                                     rel_tol=1e-9, abs_tol=1e-8))
    return {"status": "ok" if complete else "unavailable", "inventory": values,
            "fluid_zones": zones, "energy": energy}


def cold_reopen_check(
    cas_path: str | Path,
    dat_path: str | Path,
    *,
    iterations: int = 5,
    dimension: int = 3,
    processor_count: int = 1,
    start_timeout: int = 240,
    inventory_only: bool = False,
) -> dict[str, Any]:
    """Reopen an isolated copy for a read-only fluid inventory or N verification steps."""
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

        def check(session):
            session.settings.file.read_case_data(file_name=str(cas_copy))
            if inventory_only:
                return {
                    **_fluid_inventory_check(session), "reloaded": True,
                    "iterations_requested": 0, "cas_sha256": sha256_file(cas_copy),
                    "dat_sha256": sha256_file(dat_copy),
                }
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

        return _run_solver(pf.launch_fluent, check, tmp, dimension, processor_count, start_timeout,
                           start_transcript=not inventory_only)
    finally:
        _release_scratch(tmp)
