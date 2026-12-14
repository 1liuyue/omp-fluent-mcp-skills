"""Standalone child-process runner for headless Ansys Workbench status probing."""
from __future__ import annotations

import json
import shutil
import socket
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from ._protocol import MARKER, pkg_version, run_worker_main
except ImportError:
    from _protocol import MARKER, pkg_version, run_worker_main

STATE_SCRIPT = """import json, os, sys
wb_script_result = json.dumps({
    "framework_version": str(GetFrameworkVersion()),
    "server_working_directory": str(GetServerWorkingDirectory()),
    "workbench_python_version": sys.version,
    "server_process_cwd": os.getcwd(),
    "message_count": len(GetMessages()),
})
"""


def pid_alive(pid: int | None) -> bool | None:
    if not pid or int(pid) <= 0:
        return None
    try:
        import win32api
        import win32con
        import win32process
    except Exception:  # noqa: BLE001
        return None
    try:
        handle = win32api.OpenProcess(
            win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
        )
    except Exception:  # noqa: BLE001
        return False
    try:
        return win32process.GetExitCodeProcess(handle) == 259
    finally:
        try:
            win32api.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass


def port_open(port: int | None) -> bool | None:
    if not port:
        return None
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1.0)
    try:
        return sock.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:  # noqa: BLE001
        return None
    finally:
        sock.close()


def count_runwb2() -> int | None:
    try:
        import win32com.client

        locator = win32com.client.Dispatch("WbemScripting.SWbemLocator")
        service = locator.ConnectServer(".", "root\\cimv2")
        processes = service.ExecQuery(
            "SELECT ProcessId FROM Win32_Process WHERE Name = 'RunWB2.exe'"
        )
        return len([process.ProcessId for process in processes])
    except Exception:  # noqa: BLE001
        return None


def run_workbench_job(params: dict[str, Any]) -> dict[str, Any]:
    """Launch an owned headless Workbench server, inspect version/state, exit, and prove cleanup."""
    payload: dict[str, Any] = {
        "tool": "workbench_status",
        "started_utc": datetime.now().astimezone().isoformat(),
        "python": {
            "version": sys.version,
            "executable": sys.executable,
        },
        "requested_version": params["version"],
        "show_gui": False,
        "launched": False,
        "server_version_property": None,
        "state": {},
        "cleanup": {},
        "warnings": [],
    }
    wb = None
    exit_called = False
    pid = None
    port = None
    temp_dir = None
    payload["runwb2_before_count"] = count_runwb2()
    try:
        from ansys.workbench.core import launch_workbench

        payload["packages"] = {"ansys-workbench-core": pkg_version("ansys-workbench-core")}
        if params.get("out_dir"):
            root = Path(params["out_dir"])
            payload["workdir_mode"] = "out_dir"
        else:
            temp_dir = tempfile.mkdtemp(prefix="omp-wb-")
            root = Path(temp_dir)
            payload["workdir_mode"] = "temp"
        client_workdir = root / "client_workdir"
        server_workdir = root / "server_workdir"
        client_workdir.mkdir(parents=True, exist_ok=True)
        server_workdir.mkdir(parents=True, exist_ok=True)
        payload["workdirs"] = {
            "client": str(client_workdir),
            "server": str(server_workdir),
        }

        wb = launch_workbench(
            show_gui=False,
            version=str(params["version"]),
            client_workdir=str(client_workdir),
            server_workdir=str(server_workdir),
        )
        payload["launched"] = True
        pid = getattr(getattr(wb, "_launcher", None), "_process_id", None)
        port = getattr(wb, "_server_port", None)
        payload["endpoint"] = {
            "host": "localhost",
            "port": port,
            "transport_security": getattr(wb, "_server_security", None),
            "workbench_process_pid": pid,
        }
        payload["server_version_property"] = int(wb.server_version)
        payload["state"] = wb.run_script_string(STATE_SCRIPT) or {}
    except Exception:  # noqa: BLE001
        payload["error"] = {
            "code": "script_failed",
            "message": traceback.format_exc().strip().splitlines()[-1],
            "traceback": traceback.format_exc(),
            "error_class": "internal",
            "recovery": {"kind": "retry", "retryable": True},
        }
    finally:
        if wb is not None:
            try:
                wb.exit()
                exit_called = True
            except Exception:  # noqa: BLE001
                payload["exit_error"] = traceback.format_exc()
        alive_after = pid_alive(pid)
        if pid is not None:
            time.sleep(2.0)
            alive_after = pid_alive(pid)
        open_after = port_open(port)
        cleanup = {
            "exit_called": exit_called,
            "workbench_process_pid": pid,
            "pid_alive_after_exit": alive_after,
            "port": port,
            "port_open_after_exit": open_after,
            "runwb2_after_count": count_runwb2(),
        }
        cleanup["ok"] = bool(
            exit_called and alive_after is False and open_after is False
        )
        payload["cleanup"] = cleanup
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)
            payload["temp_workspace_removed"] = not Path(temp_dir).exists()
        payload["wrote_files"] = False
        if params.get("out_dir"):
            try:
                report_path = Path(params["out_dir"]) / "workbench_status.json"
                report_path.write_text(
                    json.dumps(payload, indent=2, default=str), encoding="utf-8"
                )
                payload["report_path"] = str(report_path)
                payload["wrote_files"] = True
            except Exception:  # noqa: BLE001
                payload["report_write_error"] = traceback.format_exc()
    return payload


def main() -> int:
    return run_worker_main(
        run_workbench_job,
        error_code="script_failed",
        error_class="internal",
        recovery_kind="retry",
    )


if __name__ == "__main__":
    raise SystemExit(main())
