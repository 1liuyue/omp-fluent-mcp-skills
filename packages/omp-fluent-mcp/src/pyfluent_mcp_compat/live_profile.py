"""Read-only live profile probe using two owned sessions.

The probe launches two serial owned Fluent sessions, reads a source mesh into
each session (source-file read-only session initialization), reads settings and
a field range, and compares the observations. It performs no Fluent Write, no
initialization, no iteration, and writes no case/data or checkpoint files.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .backend import CompatPyFluentBackend


async def _read_only_call(backend: Any, code: str) -> Any:
    validator = getattr(backend, "validate_code", None)
    if callable(validator):
        validation = await validator(code)
        if getattr(validation, "status", None) not in (None, "ok"):
            raise RuntimeError(
                "validation failed: "
                f"{getattr(validation, 'error_code', None)}: "
                f"{getattr(validation, 'message', None)}"
            )
    result = await backend.run_code(code)
    if getattr(result, "status", None) != "ok":
        raise RuntimeError(
            "execution failed: "
            f"{getattr(result, 'error_code', None)}: "
            f"{getattr(result, 'stderr', None)}"
        )
    return result


async def _read_only_session(
    backend_factory: Callable[[], Any],
    *,
    mesh: Path,
    run_dir: Path,
    product_version: str,
    role: str,
) -> dict[str, Any]:
    backend = backend_factory()
    try:
        connected = await backend.connect(
            product_version=product_version,
            dimension=3,
            precision="double",
            processor_count=1,
            ui_mode="no_gui",
            cwd=str(run_dir),
        )
        if getattr(connected, "status", None) != "ok":
            raise RuntimeError(
                getattr(connected, "message", None) or f"{role} connect failed"
            )
        await _read_only_call(
            backend, f"solver.settings.file.read_case(file_name=r'{mesh}')"
        )
        state = await backend.get_state(paths=["mesh.check_verbosity"])
        pressure = (
            await _read_only_call(
                backend,
                "__return__ = solver.fields.field_data.scalar_fields.range('pressure')",
            )
        ).return_value
        return {
            "check_verbosity": state["mesh.check_verbosity"],
            "pressure_range": pressure,
        }
    finally:
        await backend.disconnect()


async def verify_profile_live(
    *,
    mesh: Path,
    run_dir: Path,
    product_version: str,
    iterations: int = 5,
    backend_factory: Callable[[], Any] = CompatPyFluentBackend,
) -> dict[str, Any]:
    """Run a genuinely read-only two-session profile probe.

    ``iterations`` is accepted for CLI compatibility and reported as requested,
    but never executed: this probe performs no Fluent Write of any kind.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {
        "status": "FAIL",
        "mode": "read-only",
        "read_only": True,
        "mesh": str(mesh),
        "iterations_requested": int(iterations),
        "iterations_executed": 0,
        "verdict_scope": "mechanical read-only qualification; not a gate PASS",
    }
    first = await _read_only_session(
        backend_factory,
        mesh=mesh,
        run_dir=run_dir,
        product_version=product_version,
        role="initial",
    )
    second = await _read_only_session(
        backend_factory,
        mesh=mesh,
        run_dir=run_dir,
        product_version=product_version,
        role="reloaded",
    )
    result["first_session"] = first
    result["second_session"] = second
    result["reload"] = {"pressure_range": second["pressure_range"]}
    result["status"] = (
        "EVIDENCE-COMPLETE"
        if first["pressure_range"] is not None
        and second["pressure_range"] is not None
        and first["pressure_range"] == second["pressure_range"]
        and first["check_verbosity"] == second["check_verbosity"]
        else "FAIL"
    )
    return result
