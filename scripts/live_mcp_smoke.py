"""Gated live MCP stdio smoke test (never runs during check_all.py).

Enable with ``OMP_LIVE_FLUENT=1``.  Starts the configured ``pyfluent-compat``
stdio server, performs initialize/tools-list, calls connect/session_status/
settings_outline/solver_status, checks run_code visibility or rejection, and
disconnects.  This exercises the real MCP transport and wire tools instead of
calling the backend class directly.

Pass ``--case`` (and optional ``--data``/``--surface``) to additionally run the
real write path over MCP: ``connect`` loads the case, then
``apply_cfd_transaction`` initializes and iterates 5 with monitor verification,
then scalar field and area reduction are read through MCP.  Both segments start Fluent and require a working license.

Example:
  set OMP_LIVE_FLUENT=1
  .venv\\Scripts\\python.exe scripts\\live_mcp_smoke.py --dimension 2
  .venv\\Scripts\\python.exe scripts\\live_mcp_smoke.py --dimension 2 --case <abs.cas.h5> --data <abs.dat.h5>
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
import uuid
from collections import deque
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MCP_PROTOCOL_VERSION = "2025-06-18"
CHECKS: list[dict[str, Any]] = []


def record(name: str, ok: bool, detail: Any = None, *, soft: bool = False) -> None:
    """Record a check; ``soft`` diagnostics warn but never fail the smoke."""
    CHECKS.append({"name": name, "ok": bool(ok), "detail": detail, "soft": soft})
    tag = "PASS" if ok else ("WARN" if soft else "FAIL")
    print(f"[{tag}] {name}" + (f" :: {detail}" if detail else ""), flush=True)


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


def _live_write_checks(client: "McpClient", *, case: Path, data: Path | None, surface: str | None, scratch: Path) -> None:
    """Exercise the real MCP write path on a case-loaded solver session.

    ``connect`` is called with ``case_file_name``/``case_data_file_name`` so a
    case is present when this runs; that is what lets the transaction arm a
    checkpoint.  We read a scalar field and an area reduction over the MCP
    wire, then initialize and iterate through ``apply_cfd_transaction``
    (standard policy, auto light run, standard grant) with bounded monitor
    verification.  A commit or an explicit autopilot rollback both count as a
    correctly closed transaction.
    """
    # Field reads on the case loaded by ``connect``.
    target = surface
    if not target:
        inspected = client.call_tool("inspect_saved_case", {
            "case_file": str(case),
            **({"data_file": str(data)} if data is not None else {}),
        })
        candidates = [
            str(name) for name in (inspected.get("surfaces") or []) if str(name).startswith("wall")
        ]
        target = candidates[0] if candidates else None
        record("surface_discovered", bool(target), target)
        if not target:
            return

    solver_status = client.call_tool("solver_status", {})
    record(
        "solver_status_readable",
        not solver_status.get("_isError") and "initialized" in solver_status,
        {"initialized": solver_status.get("initialized")},
    )
    field = client.call_tool("get_field_data", {
        "field_name": "pressure", "surfaces": [target], "sample_limit": 4,
    })
    field_ok = field.get("status") == "ok" and any(
        isinstance(v, dict) and v.get("stats", {}).get("finite_count", 0) > 0
        for v in (field.get("results") or {}).values()
    )
    record("field_scalar", field_ok, field.get("error_code"))
    reduction = client.call_tool("compute_field_reduction", {
        "operation": "area", "locations": [target], "units": "m^2",
    })
    record(
        "field_reduction",
        reduction.get("status") == "ok" and isinstance(reduction.get("value"), (int, float))
        and reduction["value"] > 0,
        reduction.get("error_code"),
    )

    # (3) A solution write with bounded monitor verification.  Either a commit
    # or an explicit autopilot rollback is a correct, closed transaction; only
    # a blocked/error-before-write is a smoke failure.
    iter_dir = scratch / "txn-iterate"
    iter_dir.mkdir(parents=True, exist_ok=True)
    iterate = client.call_tool("apply_cfd_transaction", {
        "run_dir": str(iter_dir),
        "step_id": "live-mcp-smoke-iterate",
        "capability": "fluent-write",
        "patch_code": (
            "session.settings.solution.initialization.hybrid_initialize()\n"
            "session.settings.solution.run_calculation.iterate(iter_count=5)"
        ),
        "idempotency_key": "live-mcp-smoke-iterate-1",
        "verification_probe": {"monitor_sets": ["residual"]},
        "write_scope": "solution",
        "reason": "live MCP stdio smoke: bounded-verified iterate 5",
    })
    vtx = str(iterate.get("transaction_status") or "")
    closed = vtx in {"committed", "rolled_back"} and not iterate.get("_isError")
    record(
        "transaction_iterate_verified",
        closed,
        {"transaction_status": vtx, "reason": iterate.get("message") or iterate.get("error_code")},
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dimension", type=int, choices=(2, 3), default=3)
    parser.add_argument("--cwd", default=str(ROOT / "runs" / "_scratch" / "live-mcp-smoke"))
    parser.add_argument("--case", default="", help="optional case file; with --data enables the real write-path checks")
    parser.add_argument("--data", default="", help="optional data file")
    parser.add_argument("--surface", default="", help="surface name for field checks (default: wall)")
    args = parser.parse_args(argv)
    if os.getenv("OMP_LIVE_FLUENT", "").strip() not in {"1", "true", "yes"}:
        print("SKIP: set OMP_LIVE_FLUENT=1 to run the live MCP smoke test")
        return 0
    case_path = Path(args.case).expanduser().resolve() if args.case else None
    data_path = Path(args.data).expanduser().resolve() if args.data else None
    if (case_path is not None and not case_path.is_file()) or (data_path is not None and not data_path.is_file()):
        print("FAIL: --case/--data must point to existing files when supplied")
        return 2
    scratch = Path(args.cwd).expanduser().resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    config = load_config()
    # The write-path segment uses standard policy so the transaction can
    # auto-initialize a truthful light run and use the standard grant without
    # an interactive Permission Grant.  The default (read-only) segment is
    # unaffected.  Explicit env values in the client config still win.
    env = config.setdefault("env", {})
    env.setdefault("OMP_FLUENT_POLICY", "standard")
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
                "resilient_mode": True,
                **({"case_file_name": str(case_path)} if case_path is not None else {}),
                **({"case_data_file_name": str(data_path)} if data_path is not None else {}),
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
            if "run_code" in tools:
                denied = client.call_tool("run_code", {"code": "print('blocked')"})
                record(
                    "run_code_policy_denied",
                    denied.get("status") == "error"
                    and denied.get("error_code") in {"run_code_disabled", "profile_tool_hidden"},
                    denied.get("error_code"),
                )
            else:
                record("run_code_hidden", True, "absent from tools/list")
            if case_path is not None:
                _live_write_checks(
                    client, case=case_path, data=data_path, surface=args.surface or None, scratch=scratch
                )
            disconnected = client.call_tool("disconnect", {})
            record("disconnect", disconnected.get("status") == "ok", disconnected.get("status"))
        else:
            record("session_status", False, "connect failed")
    except Exception as exc:  # noqa: BLE001
        record("live_mcp_smoke", False, f"{type(exc).__name__}: {exc}")
    finally:
        client.close()
    failures = [item for item in CHECKS if not item["ok"] and not item.get("soft")]
    warnings = [item for item in CHECKS if not item["ok"] and item.get("soft")]
    print(json.dumps(
        {"total": len(CHECKS), "failures": failures, "warnings": warnings},
        ensure_ascii=False,
    ), flush=True)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
