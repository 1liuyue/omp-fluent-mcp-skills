import contextlib
import io
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from omp_fluent_mcp.cli import main
from omp_fluent_mcp.config import OmpFluentConfig, profile_environment
from omp_fluent_mcp.tool_profiles import PROFILES, visible_names
from omp_fluent_mcp._resources import data_file
from pyfluent_mcp_compat.server import CompatSolveMCP, apply_cfd_transaction_binding


class DomainProfiles(unittest.IsolatedAsyncioTestCase):
    async def test_inventory_and_server(self):
        all_names = json.loads(data_file("expected-tools.json").read_bytes())["tool_names"]
        for profile, members in PROFILES.items():
            with self.subTest(profile=profile):
                self.assertFalse((members or set()) - set(all_names))
                server = CompatSolveMCP(policy="standard", tool_profile=profile)
                observed = {tool.name for tool in await server.list_tools()}
                self.assertEqual(observed, visible_names(all_names,"standard",profile))
                if profile in {"minimal","offline","post","research"}:
                    self.assertNotIn("apply_cfd_transaction",observed)

    async def test_preview_requires_matching_parameters(self):
        server = CompatSolveMCP(policy="standard",tool_profile="core")
        call = apply_cfd_transaction_binding(server)
        from omp_platform.checks.init_run import init_run
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        run = Path(temp.name) / "preview"
        init_run(run, mode="setup", decision="test preview", policy_mode="standard")
        args = dict(run_dir=str(run), step_id="validate_setup", capability="fluent-write",
                    patch_code="session.settings.solution.methods = 1", idempotency_key="test",
                    expected_readback={"solution.methods":1}, dry_run=True)
        with patch("pyfluent_mcp_compat.server.execute_approved_transaction") as execute:
            reply = await call(**args)
            self.assertTrue(reply["dry_run"], reply)
            args.update(dry_run=False, preview_sha256=reply["preview_sha256"], revision=2)
            rejected = await call(**args)
            self.assertEqual(rejected["error_code"], "invalid_arguments")
            execute.assert_not_called()


class Configuration(unittest.TestCase):
    def test_config_preserves_existing_and_handles_unicode(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "用户 config.toml"
            args = ["mcp-config","--config",str(Path(d)/"missing.toml"),
                    "--client","codex","--tool-profile","minimal","--out",str(target)]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(args),0)
                data = target.read_bytes()
                entry = tomllib.loads(data.decode())["mcp_servers"]["pyfluent-compat"]
                self.assertTrue(Path(entry["command"]).is_file())
                self.assertEqual(entry["env"]["OMP_FLUENT_TOOL_PROFILE"], "minimal")
                self.assertNotIn("PYFLUENT_CODEGEN_OUTDIR",entry["env"])
                self.assertEqual(main(args),2)
                self.assertEqual(target.read_bytes(),data)

    def test_partial_profile(self):
        self.assertEqual(profile_environment(OmpFluentConfig()),{})
        with self.assertRaises(ValueError):
            profile_environment(OmpFluentConfig(profile_manifest="missing-profile"))
