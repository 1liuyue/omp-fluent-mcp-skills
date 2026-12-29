"""Skills discovery and resource isolation over real MCP stdio, not Client(app)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import anyio
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.shared.exceptions import MCPError

from omp_platform.store import RunStore
from pyfluent_mcp_compat.catalog import CATALOG_BY_NAME

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = {"ansys-license-recovery", "fluent-data-offline", "fluent-sim-flow", "journal-figure"}
INTERNAL = {"verify-pyfluent-compat", "verify-recovery-safety"}

# The SDK closes stdin and can forcibly reap a stuck process without raising.
# Record the actual launcher return value only after graceful shutdown.
_LAUNCH = """
from pathlib import Path
from pyfluent_mcp_compat.server import launcher
code = launcher()
Path('launcher.returncode').write_text(str(code), encoding='ascii')
raise SystemExit(code)
"""


class TestSkillsStdio(unittest.TestCase):
    def test_legacy_client_without_skills_extension(self) -> None:
        anyio.run(self._exercise_stdio, False)

    def test_skills_client_discovers_only_public_skills(self) -> None:
        anyio.run(self._exercise_stdio, True)

    async def _exercise_stdio(self, enabled: bool) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = root / "skill-run"
        RunStore(run).init_run(decision="offline stdio", run_id=run.name)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-B", "-c", _LAUNCH],
            cwd=root,
            env={
                "PYTHONPATH": str(ROOT / "src"),
                "OMP_FLUENT_BACKEND": "fake",
                "OMP_FLUENT_ALLOWED_ROOTS": str(root),
                "OMP_FLUENT_WORKDIR": str(root),
            },
        )
        async with Client(
            params,
            mode="auto" if enabled else "legacy",
            extensions=[SkillsClientExtension()] if enabled else [],
            read_timeout_seconds=15,
        ) as client:
            tools = await client.list_tools()
            self.assertEqual(len(tools.tools), 31)
            self.assertCountEqual((tool.name for tool in tools.tools), CATALOG_BY_NAME)
            resources = await client.list_resources()
            self.assertIsNone(resources.next_cursor)
            roots = {urlsplit(r.uri).netloc for r in resources.resources if r.uri.startswith("skill://")}
            self.assertEqual(roots, PUBLIC)
            for name in INTERNAL:
                with self.assertRaises(MCPError) as failure:
                    await client.read_resource(f"skill://{name}/SKILL.md")
                self.assertEqual(failure.exception.code, -32602)
            if enabled:
                await self._check_skills(client)

            # A resource denial must not break subsequent ordinary tool calls.
            result = await client.call_tool("run_status", {"run_dir": str(run)})
            self.assertFalse(result.is_error, result.content)
            payload = json.loads(result.content[0].text)
            self.assertEqual(payload["status"], "ok", payload)
            self.assertEqual(payload["run_meta"]["run_id"], run.name)
        self.assertEqual((root / "launcher.returncode").read_text(encoding="ascii"), "0")

    async def _check_skills(self, client: Client) -> None:
        skills = client.extension(SkillsClientExtension)
        listed = await skills.list_skills()
        self.assertCountEqual((item.name for item in listed.skills), PUBLIC)
        for entry in listed.skills:
            fetched = await skills.get_skill(f"skill://{entry.name}/SKILL.md")
            self.assertEqual(fetched.skill, entry)
            # read_file verifies the advertised size, digest and frontmatter.
            document = await skills.read_file(entry)
            self.assertEqual(document.content, (ROOT / "skills" / entry.name / "SKILL.md").read_bytes())
            if entry.name == "fluent-sim-flow":
                reference = await skills.read_file(entry, "references/meshing.md")
                self.assertIn("fluent-watertight-polyhexcore", reference.text)
        for name in INTERNAL:
            with self.assertRaises(MCPError) as failure:
                await skills.get_skill(f"skill://{name}/SKILL.md")
            self.assertEqual(failure.exception.code, -32602)
