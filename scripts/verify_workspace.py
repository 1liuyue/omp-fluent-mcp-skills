"""Verify workspace structure, project inputs, MCP profile, package tests and skill lint.

The MCP handshake is opt-in via ``--mcp-handshake``; the default run never
starts an MCP server and never touches Fluent.
"""
from __future__ import annotations

import argparse
from collections import Counter, deque
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
from typing import Any


DEFAULT_WORKSPACE = Path(__file__).resolve().parents[1]

#: Path to the expected tool surface config.
EXPECTED_TOOLS_CONFIG = (
    Path(__file__).resolve().parents[1]
    / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "expected-tools.json"
)
PACKAGE_EXPECTED_TOOLS_CONFIG = (
    Path(__file__).resolve().parents[1]
    / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "data" / "expected-tools.json"
)


def _load_expected_tools(config_path: Path = EXPECTED_TOOLS_CONFIG) -> frozenset[str]:
    """Load expected tool names from the config file."""
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        return frozenset(data["tool_names"])
    except (OSError, ValueError, KeyError):
        return frozenset()


EXPECTED_COMPAT_TOOL_NAMES = _load_expected_tools()
EXPECTED_COMPAT_TOOLS = len(EXPECTED_COMPAT_TOOL_NAMES)

MCP_PROTOCOL_VERSION = "2025-06-18"
MCP_HANDSHAKE_TIMEOUT = 60.0
MCP_CLEANUP_TIMEOUT = 10.0
MCP_STDERR_TAIL_CHARS = 4000


class HandshakeError(Exception):
    """Fail-closed MCP protocol error carrying report evidence."""

    def __init__(self, reason: str, **evidence: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.evidence = evidence


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def result(name: str, status: str, detail: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail}


def _load_mcp_config(workspace: Path) -> dict[str, Any]:
    """Load MCP server config from .mcp.json."""
    try:
        return json.loads((workspace / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    except Exception:
        return {}


# Hard-coded tool counts in prose drift from expected-tools.json. The single
# source of truth is that file; prose must name it, never restate the number.
_TOOL_COUNT_PATTERN = re.compile(
    r"(?:固定要求|当前为|要求|共|有)\s*\d+\s*(?:个)?\s*(?:唯一)?\s*工具"
    r"|\b\d+\s+(?:unique\s+)?tools\b",
    re.IGNORECASE,
)
_TOOL_COUNT_DOCS = ("README.md", "AGENTS.md", "packages/omp-fluent-mcp/README.md", "docs/README.md")


def check_docs_tool_count(workspace: Path) -> dict[str, Any]:
    """Fail when prose hardcodes a tool count instead of pointing to the inventory."""
    offenders: list[dict[str, str]] = []
    for relative in _TOOL_COUNT_DOCS:
        path = workspace / relative
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for match in _TOOL_COUNT_PATTERN.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            offenders.append(
                {"file": relative, "line": str(line), "match": match.group(0)}
            )
    return result(
        "docs-tool-count",
        "FAIL" if offenders else "PASS",
        {"offenders": offenders, "source": "expected-tools.json"},
    )


def check_mcp(
    workspace: Path, *, require_local_config: bool = True
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    checks.append(check_docs_tool_count(workspace))
    local_missing = not (workspace / ".mcp.json").is_file() or not (
        workspace / ".vscode" / "mcp.json"
    ).is_file()
    project: dict[str, Any] = {}
    if local_missing and not require_local_config:
        checks.append(
            result(
                "mcp-config-local",
                "PASS",
                {"skipped": True, "reason": "local .mcp.json/.vscode/mcp.json not present (private machine config)"},
            )
        )
    else:
        try:
            project = json.loads((workspace / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
            vscode = json.loads((workspace / ".vscode" / "mcp.json").read_text(encoding="utf-8"))["servers"]
        except Exception as error:
            return [result("mcp-config", "FAIL", repr(error))], {}

        checks.append(result("mcp-config-match", "PASS" if project == vscode else "FAIL", sorted(project)))
        missing = [item["command"] for item in project.values() if not Path(item["command"]).is_file()]
        checks.append(result("mcp-command-paths", "PASS" if not missing else "FAIL", missing))
    try:
        project_example = json.loads((workspace / ".mcp.example.json").read_text(encoding="utf-8"))["mcpServers"]
        vscode_example = json.loads((workspace / ".vscode" / "mcp.example.json").read_text(encoding="utf-8"))["servers"]
        encoded = json.dumps({"mcpServers": project_example, "servers": vscode_example}, ensure_ascii=False)
        machine_paths = re.findall(r"(?:[A-Za-z]:\\\\|\\\\\\\\)[^\"\\s]*", encoded)
        # Generated configs come from ``omp-fluent mcp-config``; the checked-in
        # template only needs the machine-local config pointer and no secrets.
        example_entry = project_example.get("pyfluent-compat")
        env_keys_match = True
        if isinstance(example_entry, dict):
            example_env = set(example_entry.get("env") or {})
            env_keys_match = {"FLUIDS_MCP_LOG_LEVEL", "OMP_FLUENT_CONFIG"}.issubset(example_env)
        portable = project_example == vscode_example and not machine_paths and env_keys_match
        checks.append(result(
            "mcp-example-portability",
            "PASS" if portable else "FAIL",
            {
                "servers_match": project_example == vscode_example,
                "env_keys_match": env_keys_match,
                "machine_paths": machine_paths,
            },
        ))
    except Exception as error:
        checks.append(result("mcp-example-portability", "FAIL", repr(error)))
    return checks, project


def check_projects(workspace: Path, *, verify_hashes: bool = True) -> list[dict[str, Any]]:
    projects = workspace / "projects"
    checks: list[dict[str, Any]] = []
    failures: list[str] = []
    hash_failures: list[str] = []
    pair_failures: list[str] = []
    location_failures: list[str] = []
    project_count = 0

    for directory in sorted(projects.iterdir() if projects.is_dir() else []):
        if not directory.is_dir() or directory.name == "_template":
            continue
        project_count += 1
        manifest_path = directory / "project.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as error:
            failures.append(f"{directory.name}: {error!r}")
            continue
        if manifest.get("project_id") != directory.name:
            failures.append(f"{directory.name}: project_id mismatch")
        records = manifest.get("inputs")
        if not isinstance(records, list):
            failures.append(f"{directory.name}: inputs must be a list")
            continue

        ids: set[str] = set()
        pairs: dict[str, list[str]] = {}
        legacy = str(manifest.get("status", "")).startswith("legacy-migration")
        for record in records:
            if not isinstance(record, dict):
                failures.append(f"{directory.name}: input record must be an object")
                continue
            if "path" not in record:
                # Annotation-only entry: it claims no file, so it carries no hash contract.
                if not record.get("note"):
                    failures.append(f"{directory.name}: input record needs a path or a note")
                continue
            required = {
                "id", "role", "path", "size_bytes", "modified_utc", "sha256",
                "units", "units_status", "pair_id", "read_only",
            }
            if not required.issubset(record):
                failures.append(f"{directory.name}: incomplete input record")
                continue
            input_id = str(record["id"])
            if input_id in ids:
                failures.append(f"{directory.name}: duplicate input id {input_id}")
            ids.add(input_id)
            if record["read_only"] is not True:
                failures.append(f"{directory.name}/{input_id}: read_only must be true")
            path = (directory / record["path"]).resolve()
            in_project = False
            try:
                path.relative_to(directory.resolve())
                in_project = True
            except ValueError:
                # Allow explicit read-only cross-reference to a sibling project's inputs/ folder
                try:
                    rel_to_projects = path.relative_to(projects.resolve())
                    if len(rel_to_projects.parts) >= 3 and rel_to_projects.parts[1] == "inputs":
                        in_project = True
                except ValueError:
                    pass
            if not in_project and not legacy:
                location_failures.append(f"{directory.name}/{input_id}: {path}")
            if not path.is_file():
                failures.append(f"{directory.name}/{input_id}: missing {path}")
                continue
            if path.stat().st_size != record["size_bytes"]:
                hash_failures.append(f"{directory.name}/{input_id}: size changed")
                continue
            if verify_hashes:
                actual_hash = sha256_file(path)
                if actual_hash != record["sha256"]:
                    hash_failures.append(f"{directory.name}/{input_id}: sha256 changed")
            pair_id = record.get("pair_id")
            if pair_id:
                pairs.setdefault(str(pair_id), []).append(str(record["role"]))
        for pair_id, roles in pairs.items():
            if sorted(roles) != ["case", "data"]:
                pair_failures.append(f"{directory.name}/{pair_id}: roles={roles}")

    checks.append(result("project-manifests", "PASS" if not failures else "FAIL", {"projects": project_count, "problems": failures}))
    hash_detail: Any = hash_failures
    if not verify_hashes:
        hash_detail = {"verify_hashes": False, "problems": hash_failures}
    checks.append(result("project-input-hash", "PASS" if not hash_failures else "FAIL", hash_detail))
    checks.append(result("project-case-data-pairs", "PASS" if not pair_failures else "FAIL", pair_failures))
    checks.append(result("project-input-location", "PASS" if not location_failures else "FAIL", location_failures))
    return checks


def run_check(name: str, command: list[str], workspace: Path, timeout: int = 300) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            command,
            cwd=workspace,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        detail = {
            "command": command,
            "returncode": completed.returncode,
            "stdout_tail": completed.stdout[-4000:],
            "stderr_tail": completed.stderr[-4000:],
        }
        return result(name, "PASS" if completed.returncode == 0 else "FAIL", detail)
    except Exception as error:
        return result(name, "FAIL", {"command": command, "error": repr(error)})


def _read_stdout(stream: Any, messages: "queue.Queue[str | None]") -> None:
    try:
        for line in stream:
            messages.put(line)
    finally:
        messages.put(None)


def _read_stderr(stream: Any, lines: "deque[str]") -> None:
    for line in stream:
        lines.append(line)


def _send_message(stream: Any, payload: dict[str, Any]) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def _receive_result(
    messages: "queue.Queue[str | None]",
    request_id: int,
    deadline: float,
    ignored: list[str],
) -> dict[str, Any]:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HandshakeError("timeout waiting for JSON-RPC response", request_id=request_id)
        try:
            line = messages.get(timeout=remaining)
        except queue.Empty:
            raise HandshakeError("timeout waiting for JSON-RPC response", request_id=request_id)
        if line is None:
            raise HandshakeError("server exited before replying", request_id=request_id)
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            raise HandshakeError("malformed JSON from server", request_id=request_id, line=text[-500:])
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            raise HandshakeError("malformed JSON-RPC envelope", request_id=request_id, line=text[-500:])
        if payload.get("id") != request_id:
            ignored.append(text[-200:])
            continue
        if "error" in payload:
            raise HandshakeError("JSON-RPC error response", request_id=request_id, error=payload["error"])
        result = payload.get("result")
        if not isinstance(result, dict):
            raise HandshakeError("response has no result object", request_id=request_id)
        return result


def _stop_server(process: "subprocess.Popen[str] | None", timeout: float) -> dict[str, Any]:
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


def mcp_handshake(
    workspace: Path,
    servers: dict[str, Any],
    timeout: float = MCP_HANDSHAKE_TIMEOUT,
) -> dict[str, Any]:
    """Start only the configured ``pyfluent-compat`` stdio server, handshake, and stop it.

    Sends ``initialize``, ``notifications/initialized`` and ``tools/list`` and
    nothing else: no ``connect`` call and no Fluent process is ever launched.
    """
    config = servers.get("pyfluent-compat")
    detail: dict[str, Any] = {
        "server_name": None,
        "server_version": None,
        "protocol_version": None,
        "capabilities": [],
        "tool_count": 0,
        "unique_tool_count": 0,
        "tool_names": [],
        "duplicate_tools": [],
        "expected_tool_count": EXPECTED_COMPAT_TOOLS,
        "stderr_tail": "",
        "timed_out": False,
        "cleanup": {"method": "not-started", "reaped": True, "returncode": None},
        "methods_sent": [],
        "ignored_messages": [],
        "timeout_seconds": timeout,
    }
    if (
        not isinstance(config, dict)
        or not isinstance(config.get("command"), str)
        or not config["command"]
    ):
        detail["error"] = "pyfluent-compat server is not configured in .mcp.json"
        return result("mcp-handshake", "FAIL", detail)

    command = [config["command"], *[str(item) for item in config.get("args") or []]]
    environment = dict(os.environ)
    environment.update({str(key): str(value) for key, value in (config.get("env") or {}).items()})
    detail["command"] = command

    process: subprocess.Popen[str] | None = None
    messages: queue.Queue[str | None] = queue.Queue()
    stderr_lines: deque[str] = deque(maxlen=400)
    stdout_reader = stderr_reader = None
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
        stdout_reader = threading.Thread(target=_read_stdout, args=(process.stdout, messages), daemon=True)
        stderr_reader = threading.Thread(target=_read_stderr, args=(process.stderr, stderr_lines), daemon=True)
        stdout_reader.start()
        stderr_reader.start()
        deadline = time.monotonic() + timeout

        detail["methods_sent"].append("initialize")
        _send_message(process.stdin, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "verify-workspace", "version": "1"},
            },
        })
        initialized = _receive_result(messages, 1, deadline, detail["ignored_messages"])
        server_info = initialized.get("serverInfo")
        if (
            not isinstance(server_info, dict)
            or not isinstance(server_info.get("name"), str)
            or not isinstance(server_info.get("version"), str)
            or not isinstance(initialized.get("protocolVersion"), str)
        ):
            raise HandshakeError("initialize response is missing serverInfo.name/version", response=initialized)
        detail["server_name"] = server_info["name"]
        detail["server_version"] = server_info["version"]
        detail["protocol_version"] = initialized["protocolVersion"]
        capabilities = initialized.get("capabilities")
        detail["capabilities"] = sorted(capabilities) if isinstance(capabilities, dict) else []

        detail["methods_sent"].append("notifications/initialized")
        _send_message(process.stdin, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        detail["methods_sent"].append("tools/list")
        _send_message(process.stdin, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        listing = _receive_result(messages, 2, deadline, detail["ignored_messages"])
        tools = listing.get("tools")
        if not isinstance(tools, list):
            raise HandshakeError("tools/list result has no tools list", result=repr(listing)[:500])
        names: list[str] = []
        for tool in tools:
            if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"]:
                raise HandshakeError("tools/list entry is malformed", entry=repr(tool)[:300])
            names.append(tool["name"])
        counts = Counter(names)
        detail["tool_count"] = len(names)
        detail["tool_names"] = sorted(counts)
        detail["unique_tool_count"] = len(counts)
        detail["duplicate_tools"] = sorted(name for name, count in counts.items() if count > 1)
    except HandshakeError as error:
        detail["error"] = error.reason
        detail["evidence"] = error.evidence
        detail["timed_out"] = "timeout" in error.reason
    except Exception as error:
        detail["error"] = repr(error)
    finally:
        detail["cleanup"] = _stop_server(process, MCP_CLEANUP_TIMEOUT)
        for thread in (stdout_reader, stderr_reader):
            if thread is not None:
                thread.join(timeout=1.0)
        detail["stderr_tail"] = "".join(stderr_lines)[-MCP_STDERR_TAIL_CHARS:]

    expected = EXPECTED_COMPAT_TOOL_NAMES
    env = config.get("env") or {}
    if env.get("OMP_FLUENT_TOOL_PROFILE") or env.get("OMP_FLUENT_POLICY"):
        from omp_fluent_mcp.tool_profiles import visible_names
        expected = visible_names(expected, env.get("OMP_FLUENT_POLICY", "strict"),
                                 env.get("OMP_FLUENT_TOOL_PROFILE", "full"))
        detail["expected_tool_count"] = len(expected)
    if "error" not in detail:
        if detail["duplicate_tools"]:
            detail["error"] = "duplicate tool names reported by server"
        elif detail["unique_tool_count"] != len(expected):
            detail["error"] = (
                f"expected {len(expected)} unique tools, got {detail['unique_tool_count']}"
            )
        else:
            seen = set(detail["tool_names"])
            missing = sorted(expected - seen)
            extra = sorted(seen - expected)
            detail["missing_tools"] = missing
            detail["extra_tools"] = extra
            if missing or extra:
                detail["error"] = (
                    f"tool set differs from the declared inventory: "
                    f"missing {missing}, extra {extra}"
                )
    if not detail["cleanup"]["reaped"]:
        detail["error"] = detail.get("error") or "owned server process was not reaped"
    elif detail["cleanup"]["method"] == "kill":
        detail["error"] = detail.get("error") or "owned server process ignored termination"
    return result("mcp-handshake", "FAIL" if detail.get("error") else "PASS", detail)


def external_checks(
    workspace: Path,
    servers: dict[str, Any],
    report_path: Path,
    *,
    skip_test_suites: bool = False,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    compat = servers.get("pyfluent-compat", {})
    env = compat.get("env", {})
    server_command = Path(compat.get("command", ""))
    verifier = server_command.with_name("omp-pyfluent-compat.exe")
    manifest = env.get("OMP_PYFLUENT_PROFILE_MANIFEST")
    ansys_root = env.get("AWP_ROOT242")
    if manifest and ansys_root and verifier.is_file():
        checks.append(run_check(
            "strict-profile",
            [str(verifier), "verify-profile", "--manifest", manifest, "--ansys-root", ansys_root,
             "--report", str(report_path.parent / "profile-verification.json")],
            workspace,
        ))
    else:
        checks.append(result("strict-profile", "FAIL", "profile verifier configuration is incomplete"))

    python = Path(sys.executable)
    checks.append(run_check("pip-check", [str(python), "-m", "pip", "check"], workspace))
    if not skip_test_suites:
        checks.append(run_check(
            "mcp-compat-tests",
            [str(python), "-m", "unittest", "discover", "-s", "packages/omp-fluent-mcp/tests"],
            workspace,
        ))
        checks.append(run_check(
            "fluent-sim-flow-lint",
            [str(python), ".omp/skills/fluent-sim-flow/scripts/lint.py"],
            workspace,
        ))
        checks.append(run_check(
            "fluent-sim-flow-figure-qc-tests",
            [str(python), "-m", "unittest", "discover", "-s", ".omp/skills/fluent-sim-flow/tests"],
            workspace,
        ))
    return checks


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--structure-only", action="store_true")
    parser.add_argument(
        "--no-input-hashes",
        action="store_true",
        help="Skip sha256 verification of project inputs (sizes and pairs are still checked). "
             "Used by the fast static gate.",
    )
    parser.add_argument(
        "--skip-test-suites",
        action="store_true",
        help="Skip re-running skill lint/tests and mcp-compat tests when already run by an outer orchestrator.",
    )
    parser.add_argument(
        "--mcp-handshake",
        action="store_true",
        help="Opt in to one stdio handshake with the configured pyfluent-compat server "
             "(initialize, notifications/initialized, tools/list). Never calls connect or Fluent.",
    )
    parser.add_argument("--mcp-handshake-timeout", type=float, default=MCP_HANDSHAKE_TIMEOUT)
    parser.add_argument(
        "--run-dir",
        type=Path,
        action="append",
        default=[],
        help="Validate one or more run directories (runs validate_run.py on each).",
    )
    parser.add_argument(
        "--sync-tools",
        action="store_true",
        help="Read the live tools/list from pyfluent-compat and update expected-tools.json.",
    )
    return parser.parse_args(argv)


def check_run_dir(workspace: Path, run_dir: Path) -> dict[str, Any]:
    """Validate one run directory via the packaged validate_run module."""
    validator = workspace / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks" / "validate_run.py"
    if not validator.is_file():
        return {
            "name": f"run:{run_dir.name}",
            "status": "FAIL",
            "detail": f"validate_run.py not found: {validator}",
        }
    if not run_dir.is_dir():
        return {
            "name": f"run:{run_dir.name}",
            "status": "FAIL",
            "detail": f"not a directory: {run_dir}",
        }
    try:
        proc = subprocess.run(
            [sys.executable, str(validator), str(run_dir)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "name": f"run:{run_dir.name}",
            "status": "FAIL",
            "detail": f"validator error: {exc}",
        }
    detail = proc.stdout.strip()[:2000] if proc.stdout else proc.stderr.strip()[:2000]
    return result(
        "run:" + run_dir.name,
        "PASS" if proc.returncode == 0 else "FAIL",
        {"exit": proc.returncode, "output": detail},
    )


_EXPECTED_CFD_AGENTS = (
    ("cfd-pre-checker", "pre-checker"),
    ("cfd-generator", "generator"),
    ("cfd-runner", "runner"),
    ("cfd-corrector", "corrector"),
    ("cfd-final-reviewer", "final-reviewer"),
)
_AGENT_SCRIPT_REF_RE = re.compile(r"python\s+-m\s+(omp_platform(?:\.[A-Za-z0-9_]+)+)")


def _parse_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line and not line.startswith((" ", "\t", "-")):
            key, value = line.split(":", 1)
            meta[key.strip()] = value.strip()
    return meta


def check_agents(workspace: Path) -> list[dict[str, Any]]:
    """Validate .omp/agents/cfd-*.md frontmatter, script references and stage coverage."""
    agents_dir = workspace / ".omp" / "agents"
    if not agents_dir.is_dir():
        return [result("omp-agents", "FAIL", "missing .omp/agents directory")]

    problems: list[str] = []
    present_roles: list[str] = []
    for agent_name, stage in _EXPECTED_CFD_AGENTS:
        path = agents_dir / f"{agent_name}.md"
        if not path.is_file():
            problems.append(f"missing {path.relative_to(workspace).as_posix()}")
            continue
        present_roles.append(agent_name)
        text = path.read_text(encoding="utf-8")
        meta = _parse_frontmatter(text)
        if meta.get("name") != agent_name:
            problems.append(f"{agent_name}.md: frontmatter name={meta.get('name')!r} != {agent_name!r}")
        for req_key in ("description", "model"):
            if not meta.get(req_key):
                problems.append(f"{agent_name}.md: missing frontmatter {req_key!r}")
        pkg_src = workspace / "packages" / "omp-fluent-mcp" / "src"
        for module_ref in sorted(set(_AGENT_SCRIPT_REF_RE.findall(text))):
            module_path = pkg_src.joinpath(*module_ref.split("."))
            if not (module_path.with_suffix(".py").is_file() or (module_path / "__init__.py").is_file()):
                problems.append(f"{agent_name}.md: missing referenced module {module_ref}")
        # Ensure review_archive.py knows this stage
        if stage not in text:
            problems.append(f"{agent_name}.md: does not mention stage {stage!r}")

    archive_script = workspace / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks" / "review_archive.py"
    if archive_script.is_file():
        archive_text = archive_script.read_text(encoding="utf-8")
        for _, stage in _EXPECTED_CFD_AGENTS:
            if f'"{stage}"' not in archive_text:
                problems.append(f"review_archive.py missing stage {stage!r}")
    else:
        problems.append("missing review_archive.py")

    return [
        result(
            "omp-agents",
            "PASS" if not problems else "FAIL",
            {"agents": present_roles, "problems": problems},
        ),
        *_check_skills_bridge(workspace),
    ]


def _check_skills_bridge(workspace: Path) -> list[dict[str, Any]]:
    """When .agents/skills.json is present, verify every entry resolves to valid SKILL.md folders."""
    skills_manifest = workspace / ".agents" / "skills.json"
    if not skills_manifest.is_file():
        return []
    problems: list[str] = []
    discovered: list[str] = []
    try:
        payload = json.loads(skills_manifest.read_text(encoding="utf-8"))
        entries = payload.get("entries")
        if not isinstance(entries, list) or not entries:
            problems.append(".agents/skills.json: entries must be a non-empty list")
            entries = []
    except Exception as exc:
        return [result("skills-bridge", "FAIL", repr(exc))]

    for entry in entries:
        rel_path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(rel_path, str) or not rel_path.strip():
            problems.append(f"invalid entry in .agents/skills.json: {entry!r}")
            continue
        target_dir = (workspace / rel_path).resolve()
        if not target_dir.is_dir():
            problems.append(f"missing skill root {rel_path!r}")
            continue
        skills_found = sorted(
            child.name for child in target_dir.iterdir()
            if child.is_dir() and (child / "SKILL.md").is_file()
        )
        if not skills_found:
            problems.append(f"no SKILL.md subdirectories under {rel_path!r}")
        discovered.extend(skills_found)

    return [
        result(
            "skills-bridge",
            "PASS" if not problems else "FAIL",
            {"skills": sorted(set(discovered)), "problems": problems},
        )
    ]


def _sync_tools(workspace: Path) -> int:
    """Read live tools/list from pyfluent-compat and update expected-tools.json."""
    config_path = EXPECTED_TOOLS_CONFIG
    servers = _load_mcp_config(workspace)
    config = servers.get("pyfluent-compat", {})
    env = config.get("env") or {}
    if (env.get("OMP_FLUENT_TOOL_PROFILE", "full") != "full"
            or env.get("OMP_FLUENT_POLICY", "strict") != "strict"):
        print("sync-tools requires strict/full inventory", file=sys.stderr)
        return 1
    command = config.get("command")
    if not command:
        print("verify_workspace.py: pyfluent-compat server not configured in .mcp.json", file=sys.stderr)
        return 1
    server_cmd = Path(command)
    if not server_cmd.is_absolute():
        server_cmd = workspace / server_cmd
    try:
        proc = subprocess.run(
            [str(server_cmd), "--transport", "stdio"],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "verify-sync", "version": "1"}}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n",
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=MCP_HANDSHAKE_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"verify_workspace.py: handshake failed: {exc}", file=sys.stderr)
        return 1
    tool_names = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("id") == 2 and "result" in msg:
            tools = msg["result"].get("tools", [])
            tool_names = sorted(t["name"] for t in tools if "name" in t)
            break
    if not tool_names:
        print("verify_workspace.py: no tools/list response received", file=sys.stderr)
        return 1
    config_data = {
        "schema_version": 1,
        "description": "Expected pyfluent-compat tool surface (v242-sp0). Update via verify_workspace.py --sync-tools.",
        "tool_count": len(tool_names),
        "tool_names": tool_names,
    }
    payload = json.dumps(config_data, indent=2, ensure_ascii=False) + "\n"
    try:
        config_path.write_text(payload, encoding="utf-8")
        if PACKAGE_EXPECTED_TOOLS_CONFIG.is_file():
            PACKAGE_EXPECTED_TOOLS_CONFIG.write_text(payload, encoding="utf-8")
    except OSError as exc:
        print(f"verify_workspace.py: cannot write config: {exc}", file=sys.stderr)
        return 1
    print(f"Synced {len(tool_names)} tools to {config_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    workspace = args.workspace.resolve()
    report_path = (args.report or workspace / "runs" / "workspace-verification.json").resolve()

    if args.sync_tools:
        return _sync_tools(workspace)

    checks, servers = check_mcp(workspace, require_local_config=not args.structure_only)
    checks.extend(check_projects(workspace, verify_hashes=not args.no_input_hashes))
    checks.extend(check_agents(workspace))
    if not args.structure_only:
        checks.extend(
            external_checks(
                workspace,
                servers,
                report_path,
                skip_test_suites=bool(args.skip_test_suites),
            )
        )
    if args.mcp_handshake:
        checks.append(mcp_handshake(workspace, servers, timeout=args.mcp_handshake_timeout))
    for run_dir in args.run_dir:
        checks.append(check_run_dir(workspace, run_dir.resolve()))
    status = "PASS" if checks and all(item["status"] == "PASS" for item in checks) else "FAIL"
    report = {
        "schema_version": 1,
        "status": status,
        "workspace": str(workspace),
        "checked_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "mode": "structure-only" if args.structure_only else "full",
        "input_hashes": not args.no_input_hashes,
        "mcp_handshake": bool(args.mcp_handshake),
        "checks": checks,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": status, "report": str(report_path)}, ensure_ascii=False))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
