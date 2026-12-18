"""Optional FreeCAD MCP helper for the demo (launch, RPC, clean shutdown).

FreeCAD is an optional external modeling tool, not part of the packaged MCP
server.  The helper only talks to a FreeCAD process it starts itself on a
loopback XML-RPC port; it never kills unrelated FreeCAD processes.
"""
from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import xmlrpc.client
from pathlib import Path
from typing import Any, Iterator

DEFAULT_PORT = 9875


def find_freecad_exe(explicit: str | None = None) -> Path:
    candidate = explicit or os.environ.get("FREECAD_EXE") or shutil.which("freecad") or shutil.which("FreeCAD")
    if not candidate:
        raise FileNotFoundError(
            "FreeCAD executable not found; pass --freecad-exe or set FREECAD_EXE"
        )
    path = Path(candidate).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"FreeCAD executable does not exist: {path}")
    return path


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


class _TimeoutTransport(xmlrpc.client.Transport):
    """XML-RPC transport with an explicit socket timeout so hung RPCs never block forever."""

    def __init__(self, timeout: float = 30.0) -> None:
        super().__init__()
        self._timeout = float(timeout)

    def make_connection(self, host: Any) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(host, timeout=self._timeout)


def _rpc(port: int, *, timeout: float = 30.0) -> xmlrpc.client.ServerProxy:
    return xmlrpc.client.ServerProxy(
        f"http://127.0.0.1:{port}",
        transport=_TimeoutTransport(timeout=timeout),
        allow_none=True,
    )


def execute_code(port: int, code: str, *, timeout: int = 120) -> dict[str, Any]:
    result = _rpc(port, timeout=max(float(timeout) + 15.0, 30.0)).execute_code(code, int(timeout), False)
    if not isinstance(result, dict):
        raise RuntimeError(f"unexpected FreeCAD RPC response: {result!r}")
    if result.get("error"):
        raise RuntimeError(str(result["error"]))
    return result


def _shutdown(port: int, process: subprocess.Popen[Any]) -> None:
    """Ask the owned FreeCAD GUI to close, then terminate only our process."""
    try:
        _rpc(port, timeout=5.0).execute_code(
            "import FreeCADGui; FreeCADGui.getMainWindow().close()", 10, False
        )
    except Exception:
        pass
    try:
        process.wait(timeout=8)
        return
    except subprocess.TimeoutExpired:
        pass
    # GUI close may leave the launcher alive; this is our own spawned process.
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


@contextlib.contextmanager
def freecad_session(
    freecad_exe: str | None = None,
    *,
    port: int = DEFAULT_PORT,
    startup_timeout: float = 60.0,
) -> Iterator[dict[str, Any]]:
    exe = find_freecad_exe(freecad_exe)
    if int(port) != DEFAULT_PORT:
        raise ValueError(
            f"custom FreeCAD RPC port {port} is unsupported because FreeCADMCP binds {DEFAULT_PORT}; "
            f"omit --port or use {DEFAULT_PORT}"
        )
    if port_open(port):
        raise RuntimeError(
            f"port {port} is already in use; refusing to attach to or kill an unknown FreeCAD process"
        )
    process = subprocess.Popen([str(exe)], cwd=str(exe.parent))
    try:
        deadline = time.monotonic() + startup_timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    f"FreeCAD exited during startup with code {process.returncode}"
                )
            if port_open(port):
                try:
                    status = _rpc(port, timeout=5.0).get_rpc_status()
                    if status:
                        break
                except Exception as exc:  # noqa: BLE001 - retry until deadline
                    last_error = exc
            time.sleep(0.5)
        else:
            raise TimeoutError(f"FreeCAD RPC did not become ready on port {port}: {last_error}")
        yield {"port": port, "process": process, "exe": str(exe)}
    finally:
        _shutdown(port, process)


def run_script_file(port: int, script: str | Path, timeout: int = 120) -> dict[str, Any]:
    code = Path(script).read_text(encoding="utf-8")
    return execute_code(port, code, timeout=timeout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freecad-exe", default=None)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--script", type=Path, help="FreeCAD Python snippet to execute over RPC")
    parser.add_argument("--code", help="inline FreeCAD Python snippet to execute over RPC")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    if not args.script and not args.code:
        parser.error("pass --script or --code")
    with freecad_session(args.freecad_exe, port=args.port) as session:
        if args.script:
            result = run_script_file(session["port"], args.script, timeout=args.timeout)
        else:
            result = execute_code(session["port"], args.code, timeout=args.timeout)
    print(json.dumps({"status": "ok", "output": result.get("output", "")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
