"""Gated live MCP stdio smoke test (never runs during check_all.py).

Enable with ``OMP_LIVE_FLUENT=1``.  Starts the configured ``pyfluent-compat``
stdio server, performs initialize/tools-list, calls connect/session_status/
settings_outline/solver_status, verifies run_code is rejected by policy, and
disconnects.  This exercises the real MCP transport and wire tools instead of
calling the backend class directly.

Example:
  set OMP_LIVE_FLUENT=1
  .venv\\Scripts\\python.exe scripts\\live_mcp_smoke.py --dimension 2
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MCP_PROTOCOL_VERSION = "2025-06-18"
CHECKS: list[dict[str, Any]] = []


def record(name: str, ok: bool, detail: Any = None) -> None:
    CHECKS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""), flush=True)


def load_config() -> dict[str, Any]:
    for rel in (".mcp.json", ".vscode/mcp.json"):
        path = ROOT / rel
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        servers = data.get("mcpServers") or data.get("servers") or {}
        server = servers.get("pyfluent-compat")
        if isinstance(server, dict):
            return server
    raise FileNotFoundError("pyfluent-compat server config not found in .mcp.json/.vscode/mcp.json")


def _read_stdout(stream: Any, messages: queue.Queue[str | None]) -> None:
    try:
        for line in stream:
            messages.put(line)
    finally:
        messages.put(None)


class McpClient:
    def __init__(self, config: dict[str, Any], timeout: float = 90.0) -> None:
        command = [str(config["command"]), *[str(item) for item in config.get("args") or []]]
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in (config.get("env") or {}).items()})
        self.process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self.messages: queue.Queue[str | None] = queue.Queue()
        self.stderr_lines: deque[str] = deque(maxlen=200)
        self.reader = threading.Thread(target=_read_stdout, args=(self.process.stdout, self.messages), daemon=True)
        self.err_reader = threading.Thread(
            target=lambda: [self.stderr_lines.append(line) for line in self.process.stderr],
            daemon=True,
        )
        self.reader.start()
        self.err_reader.start()
        self.timeout = timeout
        self.next_id = 1

    def _send(self, payload: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"timeout waiting for {method}")
            try:
                line = self.messages.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError(f"timeout waiting for {method}")
            if line is None:
                raise RuntimeError(f"server exited before replying to {method}")
            text = line.strip()
            if not text:
                continue
            payload = json.loads(text)
            if payload.get("id") != request_id:
                continue
            if "error" in payload:
                raise RuntimeError(f"JSON-RPC error for {method}: {payload['error']}")
            result = payload.get("result")
            if not isinstance(result, dict):
                raise RuntimeError(f"malformed result for {method}: {payload!r}")
            return result

    def initialize(self) -> dict[str, Any]:
        result = self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "live-mcp-smoke", "version": "1"},
            },
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return result

    def tools_list(self) -> list[str]:
        result = self.request("tools/list", {})
        return [str(tool.get("name")) for tool in result.get("tools") or [] if isinstance(tool, dict)]

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        result = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        content = result.get("content") or []
        if content and isinstance(content[0], dict) and content[0].get("type") == "text":
            text = content[0].get("text", "")
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                payload = {"text": text}
        else:
            payload = result
        if isinstance(payload, dict):
            payload.setdefault("_isError", bool(result.get("isError")))
        return payload if isinstance(payload, dict) else {"value": payload}

    def close(self) -> None:
        try:
            if self.process.stdin and not self.process.stdin.closed:
                self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.reader.join(timeout=1)
        self.err_reader.join(timeout=1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dimension", type=int, choices=(2, 3), default=3)
    parser.add_argument("--cwd", default=str(ROOT / "runs" / "_scratch" / "live-mcp-smoke"))
    args = parser.parse_args(argv)
    if os.getenv("OMP_LIVE_FLUENT", "").strip() not in {"1", "true", "yes"}:
        print("SKIP: set OMP_LIVE_FLUENT=1 to run the live MCP smoke test")
        return 0
    scratch = Path(args.cwd).expanduser().resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    config = load_config()
    client = McpClient(config)
    try:
        init = client.initialize()
        record("initialize", isinstance(init.get("serverInfo"), dict), init.get("serverInfo"))
        tools = client.tools_list()
        record("tools/list", len(tools) > 0, {"count": len(tools), "has_connect": "connect" in tools})
        connected = client.call_tool("connect", {
            "backend_kind": "pyfluent",
            "connect_kwargs": {
                "product_version": "24.2",
                "mode": "solver",
                "ui_mode": "no_gui",
                "processor_count": 1,
                "cwd": str(scratch),
                "dimension": args.dimension,
            },
        })
        record("connect", connected.get("status") == "ok", connected.get("message") or connected.get("status"))
        if connected.get("status") == "ok":
            status = client.call_tool("session_status", {})
            record("session_status", bool(status.get("connected")) and not status.get("_isError"), status.get("connected"))
            outline = client.call_tool("settings_outline", {"paths": ["setup.general"]})
            record("settings_outline", outline.get("status") == "ok", outline.get("status"))
            solver_status = client.call_tool("solver_status", {})
            record(
                "solver_status",
                not solver_status.get("_isError") and "initialized" in solver_status,
                {"initialized": solver_status.get("initialized"), "solver_mode": solver_status.get("solver_mode")},
            )
            denied = client.call_tool("run_code", {"code": "print('blocked')"})
            record("run_code_policy_denied", denied.get("status") == "error" and denied.get("error_code") == "run_code_disabled", denied.get("error_code"))
            disconnected = client.call_tool("disconnect", {})
            record("disconnect", disconnected.get("status") == "ok", disconnected.get("status"))
        else:
            record("session_status", False, "connect failed")
    except Exception as exc:  # noqa: BLE001
        record("live_mcp_smoke", False, f"{type(exc).__name__}: {exc}")
    finally:
        client.close()
    failures = [item for item in CHECKS if not item["ok"]]
    print(json.dumps({"total": len(CHECKS), "failures": failures}, ensure_ascii=False), flush=True)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
