"""Gated live Fluent smoke test for pyfluent-compat tools.

Never runs during ``check_all.py``. Enable explicitly:

  set OMP_LIVE_FLUENT=1
  set OMP_LIVE_CASE=...\\case.cas.h5
  set OMP_LIVE_DATA=...\\data.h5
  .venv\\Scripts\\python.exe scripts\\live_smoke.py --dimension 2

Use a small case: live field requests materialize solver arrays and a large
case can exhaust memory. ``--skip-fields`` skips those checks. Pass
``--dimension 2`` for 2D cases (Fluent defaults to 3D and rejects 2D cases
with "File has wrong dimensions").
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]

from pyfluent_mcp_compat.backend import CompatPyFluentBackend  # noqa: E402

CHECKS: list[dict] = []


def load_mcp_env() -> None:
    for relative in (".mcp.json", ".vscode/mcp.json"):
        path = ROOT / relative
        if not path.is_file():
            continue
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        servers = config.get("mcpServers") or config.get("servers") or {}
        server = servers.get("pyfluent-compat") or {}
        for key, value in (server.get("env") or {}).items():
            os.environ.setdefault(key, str(value))
        return


def record(name: str, ok: bool, detail=None) -> None:
    CHECKS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))


async def attempt(name: str, factory, predicate=lambda value: True):
    try:
        value = await factory()
    except Exception as exc:  # noqa: BLE001 - report and continue
        record(name, False, f"{type(exc).__name__}: {exc}")
        return None
    ok = bool(predicate(value))
    record(name, ok, value if not ok else None)
    return value


async def main() -> int:
    if os.getenv("OMP_LIVE_FLUENT", "").strip() not in {"1", "true", "yes"}:
        print("SKIP: set OMP_LIVE_FLUENT=1 to run the live Fluent smoke test")
        return 0
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", default=os.getenv("OMP_LIVE_CASE", ""))
    parser.add_argument("--data", default=os.getenv("OMP_LIVE_DATA", ""))
    parser.add_argument("--cwd", default=str(ROOT / "runs" / "_scratch" / "live-smoke"))
    parser.add_argument("--skip-fields", action="store_true")
    parser.add_argument("--surface", default=os.getenv("OMP_LIVE_SURFACE", ""))
    parser.add_argument("--dimension", type=int, choices=(2, 3), default=None)
    args = parser.parse_args()
    case_path = Path(args.case).expanduser().resolve() if args.case else None
    data_path = Path(args.data).expanduser().resolve() if args.data else None
    if case_path is None or not case_path.is_file():
        print("SKIP: pass --case or set OMP_LIVE_CASE to an existing case file")
        return 0
    if data_path is not None and not data_path.is_file():
        print(f"SKIP: data file not found: {data_path}")
        return 0
    load_mcp_env()
    scratch = Path(args.cwd).expanduser().resolve()
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)
    backend = CompatPyFluentBackend()
    try:
        connect_kwargs = {
            "product_version": "24.2",
            "mode": "solver",
            "ui_mode": "no_gui",
            "processor_count": 1,
            "cwd": str(scratch),
        }
        if args.dimension is not None:
            connect_kwargs["dimension"] = args.dimension
        connected = await attempt(
            "connect solver",
            lambda: backend.connect(**connect_kwargs),
            lambda value: getattr(value, "status", None) == "ok",
        )
        if connected is None:
            return 1
        await attempt(
            "load case",
            lambda: backend.run_code(
                f'solver.settings.file.read_case(file_name={str(case_path)!r})'
            ),
            lambda value: value.status == "ok" and "Error:" not in (value.stdout or ""),
        )
        if data_path is not None:
            await attempt(
                "load data",
                lambda: backend.run_code(
                    f'solver.settings.file.read_data(file_name={str(data_path)!r})'
                ),
                lambda value: value.status == "ok",
            )
        await attempt(
            "settings outline",
            lambda: backend.settings_outline(paths=["setup/models/viscous"]),
            lambda value: value.get("status") == "ok" and value.get("resolved") == 1,
        )
        surface = args.surface or await pick_surface(backend)
        if not args.skip_fields and surface:
            await attempt(
                "field scalar",
                lambda: backend.get_field_data(
                    field_name="pressure", surfaces=[surface], sample_limit=4
                ),
                lambda value: value.get("status") == "ok"
                and value["results"][surface]["stats"]["finite_count"] > 0,
            )
            await attempt(
                "field reduction",
                lambda: backend.compute_field_reduction(
                    operation="area", locations=[surface], units="m^2"
                ),
                lambda value: value.get("status") == "ok"
                and value.get("value", 0) > 0,
            )
        await attempt(
            "initialize",
            lambda: backend.run_code(
                "solver.settings.solution.initialization.hybrid_initialize()"
            ),
            lambda value: value.status == "ok",
        )
        await attempt(
            "iterate 5",
            lambda: backend.run_code(
                "solver.settings.solution.run_calculation.iterate(iter_count=5)"
            ),
            lambda value: value.status == "ok",
        )
        await attempt(
            "monitors",
            lambda: backend.get_monitors(tail=2),
            lambda value: (
                value.get("status") == "ok"
                and value.get("results", {}).get("residual", {}).get("returned", 0) > 0
            )
            or value.get("error_code") == "monitors_unavailable",
        )
        await attempt(
            "solver status actual iteration",
            lambda: backend.solver_status(),
            lambda value: value.get("error_code") is None
            and value.get("actual_iteration") is not None,
        )
        if data_path is not None and surface:
            await attempt(
                "inspect saved case",
                lambda: _inspect(str(case_path), str(data_path), surface),
                lambda value: value.get("status") == "ok",
            )
        await attempt(
            "snapshot capture",
            lambda: backend.capture_snapshot(out_file=str(scratch / "snapshot.cas.h5")),
            lambda value: value.get("status") == "ok",
        )
        await attempt(
            "journal",
            lambda: _journal(backend, scratch / "journal.py"),
            lambda value: value is True,
        )
    finally:
        try:
            await backend.disconnect()
        except Exception:
            pass
    failures = [item for item in CHECKS if not item["ok"]]
    print(json.dumps({"total": len(CHECKS), "failures": failures}, indent=2, default=str))
    return 0 if not failures else 1


async def _journal(backend: CompatPyFluentBackend, path: Path) -> bool:
    started = await backend.journal_control(action="start", file_name=str(path))
    stopped = await backend.journal_control(action="stop")
    return started.get("status") == "ok" and stopped.get("status") == "ok"


async def pick_surface(backend: CompatPyFluentBackend) -> str | None:
    probe = await backend.get_field_data(
        field_name="pressure", surfaces=["wall"], sample_limit=1
    )
    if probe.get("status") == "ok":
        return "wall"
    available = probe.get("available_surfaces") or []
    return available[0] if available else None


async def _inspect(case_file: str, data_file: str, surface: str) -> dict:
    from pyfluent_mcp_compat.adapter_file import inspect_saved_case_tool

    return await inspect_saved_case_tool(
        None,
        case_file=str(Path(case_file).expanduser().resolve()),
        data_file=str(Path(data_file).expanduser().resolve()),
        fields=["pressure"],
        surfaces=[surface],
        sample_limit=2,
    )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
