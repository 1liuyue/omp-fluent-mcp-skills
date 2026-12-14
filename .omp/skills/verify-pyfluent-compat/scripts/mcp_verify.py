#!/usr/bin/env python3
"""Drive the real pyfluent-compat stdio MCP server and retain proof artifacts."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
DEFAULT_CONFIG = ROOT / ".mcp.json"
DEFAULT_EXPECTED = ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "expected-tools.json"
PROTOCOL_VERSION = "2025-06-18"


class VerifyError(RuntimeError):
    pass


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")


def _read_stdout(stream: Any, messages: "queue.Queue[str | None]") -> None:
    try:
        for line in stream:
            messages.put(line)
    finally:
        messages.put(None)


def _read_stderr(stream: Any, lines: list[str]) -> None:
    for line in stream:
        lines.append(line)


def _send(stream: Any, payload: dict[str, Any], transcript: list[dict[str, Any]]) -> None:
    transcript.append({"direction": "send", "payload": payload})
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def _receive(
    messages: "queue.Queue[str | None]",
    request_id: int,
    deadline: float,
    transcript: list[dict[str, Any]],
    ignored: list[str],
) -> dict[str, Any]:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VerifyError(f"timeout waiting for response id={request_id}")
        try:
            line = messages.get(timeout=remaining)
        except queue.Empty as exc:
            raise VerifyError(f"timeout waiting for response id={request_id}") from exc
        if line is None:
            raise VerifyError("server exited before replying")
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise VerifyError(f"malformed JSON from server: {text[-300:]}") from exc
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            raise VerifyError(f"malformed JSON-RPC envelope: {text[-300:]}")
        if payload.get("id") != request_id:
            ignored.append(text[-300:])
            transcript.append({"direction": "receive-ignored", "payload": payload})
            continue
        transcript.append({"direction": "receive", "payload": payload})
        if "error" in payload:
            raise VerifyError(f"JSON-RPC error: {payload['error']}")
        result = payload.get("result")
        if not isinstance(result, dict):
            raise VerifyError("response has no result object")
        return result


def _stop(process: subprocess.Popen[str] | None, timeout: float) -> dict[str, Any]:
    if process is None:
        return {"method": "not-started", "reaped": True, "returncode": None}
    method = "stdin-eof"
    try:
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()
    except OSError:
        pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        method = "terminate"
        process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            method = "kill"
            process.kill()
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return {"method": method, "reaped": False, "returncode": None}
    return {"method": method, "reaped": True, "returncode": process.returncode}


def _load_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise VerifyError(f"MCP config not found: {path}")
    doc = json.loads(path.read_text(encoding="utf-8"))
    servers = doc.get("mcpServers") if isinstance(doc, dict) else None
    config = servers.get("pyfluent-compat") if isinstance(servers, dict) else None
    if not isinstance(config, dict) or not isinstance(config.get("command"), str) or not config["command"]:
        raise VerifyError("pyfluent-compat is not configured in .mcp.json")
    return config


def _tool_payload(result: dict[str, Any]) -> Any:
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                try:
                    return json.loads(item["text"])
                except json.JSONDecodeError:
                    return item["text"]
    return result


def _expected_tools(path: Path) -> list[str]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    names = doc.get("tool_names")
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise VerifyError(f"invalid expected tool manifest: {path}")
    return names


def run(args: argparse.Namespace) -> int:
    workspace = args.workspace.resolve()
    config_path = args.config.resolve()
    config = _load_config(config_path)
    command = [config["command"], *[str(item) for item in config.get("args") or []]]
    if not Path(command[0]).is_absolute():
        command[0] = str((workspace / command[0]).resolve())
    environment = dict(os.environ)
    configured_env = {str(key): str(value) for key, value in (config.get("env") or {}).items()}
    environment.update(configured_env)

    evidence_dir = args.evidence_dir.resolve() if args.evidence_dir else workspace / "runs" / "_scratch" / f"verify-pyfluent-compat-{_utc_stamp()}"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    transcript: list[dict[str, Any]] = []
    stderr_lines: list[str] = []
    ignored: list[str] = []
    process: subprocess.Popen[str] | None = None
    stdout_reader = stderr_reader = None
    messages: queue.Queue[str | None] = queue.Queue()
    result_doc: dict[str, Any] = {
        "schema_version": 1,
        "tool": "verify-pyfluent-compat",
        "feature": args.feature,
        "workspace": str(workspace),
        "command": command,
        "configured_env_keys": sorted(configured_env),
        "started_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "FAIL",
    }
    try:
        process = subprocess.Popen(
            command,
            cwd=workspace,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        result_doc["process_pid"] = process.pid
        stdout_reader = threading.Thread(target=_read_stdout, args=(process.stdout, messages), daemon=True)
        stderr_reader = threading.Thread(target=_read_stderr, args=(process.stderr, stderr_lines), daemon=True)
        stdout_reader.start()
        stderr_reader.start()
        deadline = time.monotonic() + args.timeout

        _send(process.stdin, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "verify-pyfluent-compat", "version": "1"},
            },
        }, transcript)
        initialized = _receive(messages, 1, deadline, transcript, ignored)
        server_info = initialized.get("serverInfo")
        if not isinstance(server_info, dict) or not server_info.get("name") or not server_info.get("version"):
            raise VerifyError("initialize response missing serverInfo.name/version")
        result_doc["server"] = server_info
        result_doc["protocol_version"] = initialized.get("protocolVersion")
        _send(process.stdin, {"jsonrpc": "2.0", "method": "notifications/initialized"}, transcript)

        _send(process.stdin, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, transcript)
        listing = _receive(messages, 2, deadline, transcript, ignored)
        tools = listing.get("tools")
        if not isinstance(tools, list):
            raise VerifyError("tools/list response missing tools")
        names = [tool.get("name") for tool in tools if isinstance(tool, dict)]
        if not all(isinstance(name, str) and name for name in names):
            raise VerifyError("tools/list contains malformed entries")
        counts = Counter(names)
        result_doc["tool_count"] = len(names)
        result_doc["unique_tool_count"] = len(counts)
        result_doc["duplicate_tools"] = sorted(name for name, count in counts.items() if count > 1)
        result_doc["tool_names"] = sorted(counts)

        if args.feature == "doctor":
            expected = _expected_tools(args.expected)
            missing = sorted(set(expected) - set(names))
            extra = sorted(set(names) - set(expected))
            result_doc["expected_tool_count"] = len(expected)
            result_doc["missing_tools"] = missing
            result_doc["extra_tools"] = extra
            if result_doc["duplicate_tools"] or missing or extra:
                raise VerifyError("tool surface differs from expected-tools.json")
        elif args.feature in {"session-status", "compatibility-report"}:
            tool_name = "session_status" if args.feature == "session-status" else "compatibility_report"
            _send(process.stdin, {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": {}},
            }, transcript)
            response = _receive(messages, 3, deadline, transcript, ignored)
            result_doc["tool_call"] = {"name": tool_name, "arguments": {}, "response": _tool_payload(response)}
        elif args.feature == "workflow-phase":
            _send(process.stdin, {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "set_workflow_phase", "arguments": {"phase": "audit"}},
            }, transcript)
            audit_response = _receive(messages, 3, deadline, transcript, ignored)
            _send(process.stdin, {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}}, transcript)
            audit_listing = _receive(messages, 4, deadline, transcript, ignored)
            audit_names = {tool.get("name") for tool in audit_listing.get("tools", []) if isinstance(tool, dict)}
            if "apply_cfd_transaction" in audit_names or "session_status" not in audit_names:
                raise VerifyError("audit phase did not hide mutating tools while retaining session_status")
            _send(process.stdin, {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "set_workflow_phase", "arguments": {"phase": "all"}},
            }, transcript)
            _receive(messages, 5, deadline, transcript, ignored)
            _send(process.stdin, {"jsonrpc": "2.0", "id": 6, "method": "tools/list", "params": {}}, transcript)
            all_listing = _receive(messages, 6, deadline, transcript, ignored)
            all_names = {tool.get("name") for tool in all_listing.get("tools", []) if isinstance(tool, dict)}
            if "apply_cfd_transaction" not in all_names:
                raise VerifyError("all phase did not restore apply_cfd_transaction")
            result_doc["phase_proof"] = {
                "audit_hides_apply_cfd_transaction": True,
                "audit_keeps_session_status": True,
                "all_restores_apply_cfd_transaction": True,
                "audit_response": _tool_payload(audit_response),
            }
        else:
            raise VerifyError(f"unknown feature: {args.feature}")

        result_doc["status"] = "PASS"
    except Exception as exc:
        result_doc["error"] = repr(exc)
    finally:
        result_doc["cleanup"] = _stop(process, args.cleanup_timeout)
        for thread in (stdout_reader, stderr_reader):
            if thread is not None:
                thread.join(timeout=1.0)
        result_doc["ignored_messages"] = ignored
        result_doc["stderr_tail"] = "".join(stderr_lines)[-4000:]
        result_doc["finished_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (evidence_dir / "transcript.jsonl").write_text(
            "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in transcript),
            encoding="utf-8",
        )
        (evidence_dir / "stderr.txt").write_text("".join(stderr_lines), encoding="utf-8")
        (evidence_dir / "result.json").write_text(
            json.dumps(result_doc, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print(json.dumps({"status": result_doc["status"], "evidence_dir": str(evidence_dir), "result": str(evidence_dir / "result.json")}, ensure_ascii=False))
    return 0 if result_doc["status"] == "PASS" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=ROOT)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--expected", type=Path, default=DEFAULT_EXPECTED)
    parser.add_argument("--evidence-dir", type=Path)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--cleanup-timeout", type=float, default=5.0)
    parser.add_argument("--feature", choices=("doctor", "session-status", "compatibility-report", "workflow-phase"), default="doctor")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
