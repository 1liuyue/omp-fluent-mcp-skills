from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from verify_workspace import EXPECTED_COMPAT_TOOLS, EXPECTED_COMPAT_TOOL_NAMES  # noqa: E402
from audit_runs import audit_layout  # noqa: E402
PROJECT_INIT = ROOT / "scripts" / "project_init.py"
VERIFY_WORKSPACE = ROOT / "scripts" / "verify_workspace.py"
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

FAKE_MCP_SERVER = r'''"""Deterministic stdio MCP server used to exercise the verifier handshake."""
import json
import sys

mode = sys.argv[1] if len(sys.argv) > 1 else "27"
mode_name, _, mode_count = mode.partition(":")
count = int(mode_count) if mode_count.isdigit() else None
from pathlib import Path

_names_file = Path(__file__).with_name("names.json")
_base = (
    json.loads(_names_file.read_text(encoding="utf-8"))
    if _names_file.exists()
    else [f"tool_{index:02d}" for index in range(32)]
)
if mode_name == "duplicate":
    total = count or len(_base)
    names = _base[: total - 1] + [_base[0]]
elif mode_name.isdigit():
    names = _base[: int(mode_name)]
else:
    names = []

print("fake-mcp-compat ready", file=sys.stderr, flush=True)

for line in sys.stdin:
    if not line.strip():
        continue
    message = json.loads(line)
    method = message.get("method")
    if method == "notifications/initialized":
        continue
    if method == "initialize":
        response = {
            "jsonrpc": "2.0",
            "id": message["id"],
            "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-compat", "version": "0.0.1"},
            },
        }
    elif method == "tools/list" and mode == "malformed":
        sys.stdout.write("{not json}\n")
        sys.stdout.flush()
        continue
    elif method == "tools/list":
        response = {
            "jsonrpc": "2.0",
            "id": message["id"],
            "result": {
                "tools": [
                    {"name": name, "description": name, "inputSchema": {"type": "object"}}
                    for name in names
                ]
            },
        }
    else:
        response = {
            "jsonrpc": "2.0",
            "id": message.get("id"),
            "error": {"code": -32601, "message": "method not found"},
        }
    sys.stdout.write(json.dumps(response) + "\n")
    sys.stdout.flush()
'''


def write_minimal_project(workspace: Path) -> None:
    project = workspace / "projects" / "pump-study"
    inputs = project / "inputs"
    inputs.mkdir(parents=True)
    (inputs / "pump.cas.h5").write_bytes(b"")
    (inputs / "pump.dat.h5").write_bytes(b"")
    records = []
    for input_id, role, name in (
        ("pump-case", "case", "pump.cas.h5"),
        ("pump-data", "data", "pump.dat.h5"),
    ):
        records.append({
            "id": input_id,
            "role": role,
            "path": f"inputs/{name}",
            "size_bytes": 0,
            "modified_utc": "1970-01-01T00:00:00Z",
            "sha256": EMPTY_SHA256,
            "units": None,
            "units_status": "verify-from-case",
            "pair_id": "pump",
            "read_only": True,
        })
    (project / "project.json").write_text(
        json.dumps({"schema_version": 1, "project_id": "pump-study", "inputs": records}),
        encoding="utf-8",
    )


def write_minimal_agents(workspace: Path) -> None:
    agents_dir = workspace / ".omp" / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    stages = (
        ("cfd-pre-checker", "pre-checker"),
        ("cfd-generator", "generator"),
        ("cfd-runner", "runner"),
        ("cfd-corrector", "corrector"),
        ("cfd-final-reviewer", "final-reviewer"),
    )
    for agent_name, stage in stages:
        (agents_dir / f"{agent_name}.md").write_text(
            (
                "---\n"
                f"name: {agent_name}\n"
                f"description: Minimal test agent for {stage}\n"
                "model: test-model\n"
                "---\n"
                f"Stage: {stage}\n"
            ),
            encoding="utf-8",
        )
    archive_script = workspace / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks" / "review_archive.py"
    archive_script.parent.mkdir(parents=True, exist_ok=True)
    archive_script.write_text(
        'STAGES = ("pre-checker", "generator", "runner", "corrector", "final-reviewer")\n',
        encoding="utf-8",
    )


def write_mcp_config(workspace: Path, servers: dict) -> None:
    portable_servers = {
        "pyfluent": {
            "type": "stdio",
            "command": ".venv/Scripts/ansys-fluent-mcp.exe",
            "env": {"AWP_ROOT242": "<ANSYS_V242_ROOT>"},
        }
    }
    (workspace / ".vscode").mkdir(exist_ok=True)
    (workspace / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    (workspace / ".vscode" / "mcp.json").write_text(json.dumps({"servers": servers}), encoding="utf-8")
    (workspace / ".mcp.example.json").write_text(
        json.dumps({"mcpServers": portable_servers}),
        encoding="utf-8",
    )
    (workspace / ".vscode" / "mcp.example.json").write_text(
        json.dumps({"servers": portable_servers}),
        encoding="utf-8",
    )


def write_handshake_workspace(workspace: Path, mode: str) -> list[str]:
    write_minimal_project(workspace)
    write_minimal_agents(workspace)
    fake_server = workspace / "fake_mcp_server.py"
    fake_server.write_text(FAKE_MCP_SERVER, encoding="utf-8")
    (workspace / "names.json").write_text(
        json.dumps(sorted(EXPECTED_COMPAT_TOOL_NAMES), indent=2), encoding="utf-8"
    )
    servers = {
        "pyfluent-compat": {
            "type": "stdio",
            "command": sys.executable,
            "args": [str(fake_server), mode],
            "env": {},
        }
    }
    write_mcp_config(workspace, servers)
    return [
        sys.executable,
        str(VERIFY_WORKSPACE),
        "--workspace",
        str(workspace),
        "--structure-only",
        "--report",
        str(workspace / "verification.json"),
    ]



class ProjectInitCliTests(unittest.TestCase):
    def test_creates_project_from_template_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            template = workspace / "projects" / "_template"
            (template / "inputs").mkdir(parents=True)
            (template / "README.md").write_text("# Project\n", encoding="utf-8")
            (template / "inputs" / "README.md").write_text("# Inputs\n", encoding="utf-8")
            (template / "project.json").write_text(
                json.dumps({"schema_version": 1, "project_id": "_template", "inputs": []}),
                encoding="utf-8",
            )

            command = [sys.executable, str(PROJECT_INIT), "pump-study", "--workspace", str(workspace)]
            created = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(created.returncode, 0, created.stderr)

            project = workspace / "projects" / "pump-study"
            self.assertEqual((project / "README.md").read_text(encoding="utf-8"), "# Project\n")
            manifest = json.loads((project / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["project_id"], "pump-study")
            self.assertEqual(manifest["inputs"], [])

            repeated = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(repeated.returncode, 2)
            self.assertIn("already exists", repeated.stderr)


class AuditLayoutTests(unittest.TestCase):
    def test_demo_directory_is_an_allowed_top_level_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "demo").mkdir()
            (workspace / "demo" / "stack_fluid_domain.STEP").write_text("solid", encoding="utf-8")
            report = audit_layout(workspace)
            self.assertEqual(report["status"], "PASS", report)
            self.assertEqual(report["violations"], [])


class VerifyWorkspaceCliTests(unittest.TestCase):
    def test_structure_only_without_private_mcp_config_is_ci_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            write_minimal_project(workspace)
            write_minimal_agents(workspace)
            example = {
                "mcpServers": {
                    "pyfluent-compat": {
                        "type": "stdio",
                        "command": ".venv/Scripts/omp-pyfluent-mcp.exe",
                        "env": {
                            "FLUIDS_MCP_LOG_LEVEL": "INFO",
                            "OMP_FLUENT_CONFIG": "<USER_CONFIG_DIR>/omp-fluent/config.toml",
                        },
                    }
                }
            }
            (workspace / ".mcp.example.json").write_text(json.dumps(example), encoding="utf-8")
            (workspace / ".vscode").mkdir()
            (workspace / ".vscode" / "mcp.example.json").write_text(
                json.dumps({"servers": example["mcpServers"]}), encoding="utf-8"
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(VERIFY_WORKSPACE),
                    "--workspace",
                    str(workspace),
                    "--structure-only",
                    "--no-input-hashes",
                    "--report",
                    str(workspace / "verification.json"),
                ],
                text=True,
                capture_output=True,
            )
            report = json.loads((workspace / "verification.json").read_text(encoding="utf-8"))
            checks = {check["name"]: check for check in report["checks"]}
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(report["status"], "PASS", checks)
            self.assertTrue(checks["mcp-config-local"]["detail"]["skipped"])

    def test_reports_valid_workspace_and_detects_changed_input(self):
        empty_sha256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            project = workspace / "projects" / "pump-study"
            inputs = project / "inputs"
            inputs.mkdir(parents=True)
            case = inputs / "pump.cas.h5"
            data = inputs / "pump.dat.h5"
            case.write_bytes(b"")
            data.write_bytes(b"")
            records = [
                {
                    "id": "pump-case",
                    "role": "case",
                    "path": "inputs/pump.cas.h5",
                    "size_bytes": 0,
                    "modified_utc": "1970-01-01T00:00:00Z",
                    "sha256": empty_sha256,
                    "units": None,
                    "units_status": "verify-from-case",
                    "pair_id": "pump",
                    "read_only": True,
                },
                {
                    "id": "pump-data",
                    "role": "data",
                    "path": "inputs/pump.dat.h5",
                    "size_bytes": 0,
                    "modified_utc": "1970-01-01T00:00:00Z",
                    "sha256": empty_sha256,
                    "units": None,
                    "units_status": "verify-from-case",
                    "pair_id": "pump",
                    "read_only": True,
                },
            ]
            (project / "project.json").write_text(
                json.dumps({"schema_version": 1, "project_id": "pump-study", "inputs": records}),
                encoding="utf-8",
            )
            (workspace / ".vscode").mkdir()
            servers = {"pyfluent": {"type": "stdio", "command": sys.executable, "env": {}}}
            (workspace / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
            (workspace / ".vscode" / "mcp.json").write_text(json.dumps({"servers": servers}), encoding="utf-8")
            portable_servers = {
                "pyfluent": {
                    "type": "stdio",
                    "command": ".venv/Scripts/ansys-fluent-mcp.exe",
                    "env": {"AWP_ROOT242": "<ANSYS_V242_ROOT>"},
                }
            }
            (workspace / ".mcp.example.json").write_text(
                json.dumps({"mcpServers": portable_servers}),
                encoding="utf-8",
            )
            (workspace / ".vscode" / "mcp.example.json").write_text(
                json.dumps({"servers": portable_servers}),
                encoding="utf-8",
            )
            write_minimal_agents(workspace)
            report = workspace / "verification.json"
            command = [
                sys.executable,
                str(VERIFY_WORKSPACE),
                "--workspace",
                str(workspace),
                "--structure-only",
                "--report",
                str(report),
            ]

            valid = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["status"], "PASS")

            data.write_bytes(b"changed")
            changed = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(changed.returncode, 1)
            result = json.loads(report.read_text(encoding="utf-8"))
            failed = {item["name"] for item in result["checks"] if item["status"] == "FAIL"}
            self.assertIn("project-input-hash", failed)

            data.write_bytes(b"")
            portable_servers["pyfluent"]["command"] = "C:\\Users\\owner\\workspace\\.venv\\Scripts\\ansys-fluent-mcp.exe"
            (workspace / ".mcp.example.json").write_text(
                json.dumps({"mcpServers": portable_servers}),
                encoding="utf-8",
            )
            (workspace / ".vscode" / "mcp.example.json").write_text(
                json.dumps({"servers": portable_servers}),
                encoding="utf-8",
            )
            machine_bound = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(machine_bound.returncode, 1)
            result = json.loads(report.read_text(encoding="utf-8"))
            failed = {item["name"] for item in result["checks"] if item["status"] == "FAIL"}
            self.assertIn("mcp-example-portability", failed)

    def test_fails_closed_when_omp_agents_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            write_minimal_project(workspace)
            write_mcp_config(workspace, {"pyfluent": {"type": "stdio", "command": sys.executable, "env": {}}})
            report = workspace / "verification.json"
            command = [
                sys.executable,
                str(VERIFY_WORKSPACE),
                "--workspace",
                str(workspace),
                "--structure-only",
                "--report",
                str(report),
            ]
            missing_agents = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(missing_agents.returncode, 1)
            result = json.loads(report.read_text(encoding="utf-8"))
            failed = {item["name"] for item in result["checks"] if item["status"] == "FAIL"}
            self.assertIn("omp-agents", failed)


class VerifyWorkspaceHandshakeTests(unittest.TestCase):
    def handshake_check(self, workspace: Path) -> dict:
        report = json.loads((workspace / "verification.json").read_text(encoding="utf-8"))
        for item in report["checks"]:
            if item["name"] == "mcp-handshake":
                return item
        self.fail("mcp-handshake check is missing from the report")

    def test_reports_expected_tools_only_when_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            command = write_handshake_workspace(workspace, str(EXPECTED_COMPAT_TOOLS))

            default = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(default.returncode, 0, default.stderr)
            default_report = json.loads((workspace / "verification.json").read_text(encoding="utf-8"))
            self.assertFalse(default_report["mcp_handshake"])
            self.assertNotIn("mcp-handshake", {item["name"] for item in default_report["checks"]})

            handshake = subprocess.run([*command, "--mcp-handshake"], text=True, capture_output=True)
            self.assertEqual(handshake.returncode, 0, handshake.stderr)
            check = self.handshake_check(workspace)
            self.assertEqual(check["status"], "PASS", check["detail"])
            detail = check["detail"]
            self.assertEqual(detail["server_name"], "fake-compat")
            self.assertEqual(detail["server_version"], "0.0.1")
            self.assertEqual(detail["protocol_version"], "2025-06-18")
            self.assertEqual(detail["expected_tool_count"], EXPECTED_COMPAT_TOOLS)
            self.assertEqual(detail["tool_count"], EXPECTED_COMPAT_TOOLS)
            self.assertEqual(detail["unique_tool_count"], EXPECTED_COMPAT_TOOLS)
            self.assertEqual(len(detail["tool_names"]), EXPECTED_COMPAT_TOOLS)
            self.assertEqual(detail["duplicate_tools"], [])
            self.assertIn("fake-mcp-compat ready", detail["stderr_tail"])
            self.assertFalse(detail["timed_out"])
            self.assertEqual(
                detail["methods_sent"],
                ["initialize", "notifications/initialized", "tools/list"],
            )
            self.assertEqual(detail["cleanup"]["method"], "stdin-eof")
            self.assertTrue(detail["cleanup"]["reaped"])

    def test_fails_closed_on_short_tool_list(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            command = write_handshake_workspace(workspace, "3")

            handshake = subprocess.run([*command, "--mcp-handshake"], text=True, capture_output=True)
            self.assertEqual(handshake.returncode, 1)
            check = self.handshake_check(workspace)
            self.assertEqual(check["status"], "FAIL")
            detail = check["detail"]
            self.assertEqual(detail["unique_tool_count"], 3)
            self.assertEqual(detail["expected_tool_count"], EXPECTED_COMPAT_TOOLS)
            self.assertIn(f"expected {EXPECTED_COMPAT_TOOLS} unique tools, got 3", detail["error"])
            self.assertFalse(detail["timed_out"])
            self.assertTrue(detail["cleanup"]["reaped"])

    def test_fails_closed_on_duplicate_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            command = write_handshake_workspace(workspace, f"duplicate:{EXPECTED_COMPAT_TOOLS}")

            handshake = subprocess.run([*command, "--mcp-handshake"], text=True, capture_output=True)
            self.assertEqual(handshake.returncode, 1)
            detail = self.handshake_check(workspace)["detail"]
            self.assertEqual(detail["tool_count"], EXPECTED_COMPAT_TOOLS)
            self.assertEqual(detail["unique_tool_count"], EXPECTED_COMPAT_TOOLS - 1)
            self.assertEqual(detail["duplicate_tools"], [sorted(EXPECTED_COMPAT_TOOL_NAMES)[0]])
            self.assertIn("duplicate tool names", detail["error"])
            self.assertTrue(detail["cleanup"]["reaped"])

    def test_fails_closed_on_malformed_response(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            command = write_handshake_workspace(workspace, "malformed")

            handshake = subprocess.run([*command, "--mcp-handshake"], text=True, capture_output=True)
            self.assertEqual(handshake.returncode, 1)
            detail = self.handshake_check(workspace)["detail"]
            self.assertEqual(detail["error"], "malformed JSON from server")
            self.assertIn("{not json}", detail["evidence"]["line"])
            self.assertEqual(detail["cleanup"]["method"], "stdin-eof")
            self.assertTrue(detail["cleanup"]["reaped"])


if __name__ == "__main__":
    unittest.main()
