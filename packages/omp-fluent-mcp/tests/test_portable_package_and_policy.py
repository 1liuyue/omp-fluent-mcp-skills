"""Tests for portable packaging, machine config CLI, MCP instructions, resources, and policy/profile modes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_fluent_mcp.config import (
    DEFAULT_DISTRIBUTED_POLICY,
    DEFAULT_DISTRIBUTED_TOOL_PROFILE,
    OmpFluentConfig,
    apply_config_to_environment,
    detect_ansys_v242,
    load_config,
    resolve_policy_mode,
    resolve_tool_profile,
    save_config,
    validate_v242_version,
)
from omp_fluent_mcp.setup_cli import build_mcp_config, run_doctor, run_setup
from omp_platform.approved_transaction import (
    ApprovedTransaction,
    CheckpointRef,
    RollbackProof,
    TransactionBlocked,
    TransactionFailed,
)
from pyfluent_mcp_compat.server import (
    CORE_TOOL_PROFILE,
    SERVER_INSTRUCTIONS,
    STRICT_ADMIN_TOOLS,
    CompatSolveMCP,
)


class _DummyNode:
    def __init__(self, initial: float = 0.5) -> None:
        self.value = initial
        self.fail_readback = False

    def get_state(self) -> float:
        return self.value

    def set_state(self, val: float) -> None:
        self.value = 999.0 if self.fail_readback else val


class _InMemoryCheckpoint:
    mode = "test-resilient"

    def __init__(self, node: _DummyNode) -> None:
        self._node = node
        self.armed = 0
        self.restored = 0
        self._saved: float | None = None

    def arm(self, *, transaction_id: str) -> CheckpointRef:
        self.armed += 1
        self._saved = self._node.value
        return CheckpointRef(
            mode=self.mode,
            name=f"cp-{self.armed}",
            identity=f"checkpoints/cp-{self.armed}.cas.h5",
            journal_seq=self.armed,
            include_data=True,
            created_utc="2026-12-17T00:00:00Z",
        )

    def rollback(self, checkpoint: CheckpointRef) -> RollbackProof:
        self.restored += 1
        if self._saved is not None:
            self._node.value = self._saved
        return RollbackProof(
            attempted=True,
            restored=True,
            identity=checkpoint.identity,
            mode=checkpoint.mode,
            restored_utc="2026-12-17T00:00:01Z",
        )


class ConfigAndSetupCLITests(unittest.TestCase):
    def test_v242_validation_accepts_v242_and_rejects_other_versions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            v242 = Path(td) / "v242"
            (v242 / "fluent").mkdir(parents=True)
            ok, msg = validate_v242_version(v242)
            self.assertTrue(ok, msg)

            v251 = Path(td) / "v251"
            (v251 / "fluent").mkdir(parents=True)
            ok2, msg2 = validate_v242_version(v251)
            self.assertFalse(ok2)
            self.assertIn("v242", msg2)

    def test_config_roundtrip_and_setup_doctor_mcp_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            v242 = base / "ANSYS Inc" / "v242"
            (v242 / "fluent").mkdir(parents=True)
            (v242 / "installer").mkdir(parents=True)
            (v242 / "installer" / "splevel.txt").write_text("0\n", encoding="utf-8")
            (v242 / "fluent" / "FLUENT.Build.win64").write_text("Build Id: 10192\n", encoding="utf-8")

            cfg_path = base / "cfg" / "config.toml"
            ws_dir = base / "ws"
            res = run_setup(
                ansys_root=str(v242),
                workspace=str(ws_dir),
                config_path=cfg_path,
            )
            self.assertEqual(res["status"], "OK")
            self.assertEqual(res["policy_mode"], DEFAULT_DISTRIBUTED_POLICY)
            self.assertEqual(res["tool_profile"], DEFAULT_DISTRIBUTED_TOOL_PROFILE)

            loaded = load_config(cfg_path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(Path(loaded.ansys_root), v242.resolve())
            self.assertEqual(loaded.policy_mode, "standard")
            self.assertEqual(loaded.tool_profile, "core")

            doc_report = run_doctor(config_path=cfg_path)
            self.assertIn(doc_report["status"], {"OK", "DEGRADED"})
            by_name = {c["name"]: c for c in doc_report["checks"]}
            self.assertEqual(by_name["ansys_v242"]["status"], "OK")
            self.assertEqual(by_name["workspace"]["status"], "OK")

            agy = build_mcp_config(client="antigravity", config_path=cfg_path)
            self.assertIn("mcpServers", agy)
            env = agy["mcpServers"]["pyfluent-compat"]["env"]
            self.assertEqual(env["OMP_FLUENT_POLICY"], "standard")
            self.assertEqual(env["OMP_FLUENT_TOOL_PROFILE"], "core")
            self.assertTrue(Path(agy["mcpServers"]["pyfluent-compat"]["command"]).is_absolute())

            vsc = build_mcp_config(client="vscode", config_path=cfg_path)
            self.assertIn("servers", vsc)

    def test_detect_v242_explicit_rejects_bad_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            found, reason = detect_ansys_v242(Path(td) / "nonexistent")
            self.assertIsNone(found)
            self.assertIn("not a valid Ansys v242", reason)
    def test_resolution_reads_config_path_and_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            cfg_path = base / "config.toml"
            save_config(
                OmpFluentConfig(
                    ansys_root=str(base / "v242"),
                    license_file="1055@localhost",
                    profile_dir=str(base / "profile"),
                    profile_manifest=str(base / "profile" / "profile-manifest.json"),
                    workspace_root=str(base / "workspace"),
                    policy_mode="standard",
                    tool_profile="core",
                    dpf_python=str(base / "dpf-python"),
                ),
                cfg_path,
            )
            (base / "profile" / "v242").mkdir(parents=True)
            (base / "profile" / "api_tree").mkdir()
            for name in ("profile-manifest.json", "api_tree/api_objects.json"):
                (base / "profile" / name).write_text("{}", encoding="utf-8")
            env_clear = {
                key: value
                for key, value in os.environ.items()
                if key
                not in {
                    "OMP_FLUENT_POLICY",
                    "OMP_FLUENT_TOOL_PROFILE",
                    "OMP_FLUENT_CONFIG",
                    "AWP_ROOT242",
                    "ANSYSLMD_LICENSE_FILE",
                    "PYFLUENT_CODEGEN_OUTDIR",
                    "OMP_PYFLUENT_PROFILE_MANIFEST",
                    "OMP_FLUENT_WORKSPACE",
                    "OMP_PYFLUENT_DPF_PYTHON",
                }
            }
            with patch.dict(os.environ, env_clear, clear=True):
                self.assertEqual(resolve_policy_mode(config_path=cfg_path), "standard")
                self.assertEqual(resolve_tool_profile(config_path=cfg_path), "core")
                self.assertEqual(resolve_policy_mode("strict", config_path=cfg_path), "strict")
                os.environ["OMP_FLUENT_POLICY"] = "strict"
                self.assertEqual(resolve_policy_mode(config_path=cfg_path), "strict")
                self.assertEqual(resolve_policy_mode(), "strict")
                os.environ.pop("OMP_FLUENT_POLICY")
                self.assertEqual(resolve_policy_mode(), "strict")  # library default without config path

            with patch.dict(os.environ, env_clear, clear=True):
                cfg = load_config(cfg_path)
                self.assertIsNotNone(cfg)
                assert cfg is not None
                apply_config_to_environment(cfg)
                self.assertEqual(os.environ["AWP_ROOT242"], str(base / "v242"))
                self.assertEqual(os.environ["ANSYSLMD_LICENSE_FILE"], "1055@localhost")
                self.assertEqual(os.environ["PYFLUENT_CODEGEN_OUTDIR"], str((base / "profile").resolve()))
                self.assertEqual(
                    os.environ["OMP_PYFLUENT_PROFILE_MANIFEST"],
                    str(base / "profile" / "profile-manifest.json"),
                )
                self.assertEqual(os.environ["OMP_FLUENT_WORKSPACE"], str(base / "workspace"))
                self.assertEqual(os.environ["OMP_PYFLUENT_DPF_PYTHON"], str(base / "dpf-python"))
                os.environ["AWP_ROOT242"] = "explicit-root"
                apply_config_to_environment(cfg)
                self.assertEqual(os.environ["AWP_ROOT242"], "explicit-root")


class MCPInstructionsProfilesAndPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_instructions_and_contract_resources_exist(self) -> None:
        srv = CompatSolveMCP(policy="standard", tool_profile="core")
        self.assertEqual(srv.instructions, SERVER_INSTRUCTIONS)
        self.assertIn("apply_cfd_transaction", srv.instructions or "")
        self.assertIn("omp://docs/gates", srv.instructions or "")

        resources = await srv.list_resources()
        uris = {str(r.uri) for r in resources}
        for required in (
            "omp://policy",
            "omp://docs",
            "omp://docs/gates",
            "omp://docs/modes",
            "omp://docs/steps",
            "omp://docs/templates",
            "omp://docs/validator-map",
        ):
            self.assertIn(required, uris)

        policy_res = await srv.read_resource("omp://policy")
        policy_doc = json.loads(policy_res.contents[0].content)
        self.assertEqual(policy_doc["policy_mode"], "standard")
        self.assertEqual(policy_doc["tool_profile"], "core")
        self.assertGreaterEqual(len(policy_doc["enforced_invariants"]), 4)

        gates_res = await srv.read_resource("omp://docs/gates")
        self.assertIn("Environment", gates_res.contents[0].content)

        docs_index = json.loads((await srv.read_resource("omp://docs")).contents[0].content)
        gates_doc = next(doc for doc in docs_index["docs"] if doc["slug"] == "gates")
        self.assertGreater(gates_doc["estimated_tokens"], 100)
        self.assertGreater(len(gates_doc["sections"]), 3)
        sub_section = next(sec for sec in gates_doc["sections"] if sec["level"] >= 2)
        section_res = await srv.read_resource(f"omp://docs/gates/{sub_section['anchor']}")
        self.assertIn(sub_section["title"], section_res.contents[0].content)
        self.assertLess(len(section_res.contents[0].content), len(gates_res.contents[0].content))
        missing = await srv.read_resource("omp://docs/gates/no-such-section")
        self.assertIn("Available sections", missing.contents[0].content)

        # Fenced code blocks and non-ASCII headings must not corrupt section anchors.
        from pyfluent_mcp_compat.server import _markdown_doc_sections

        sample = "# 标题\n```python\n# not a heading\n```\n## 二级标题\nbody\n"
        parsed = _markdown_doc_sections(sample)
        self.assertEqual([s["title"] for s in parsed], ["标题", "二级标题"])
        self.assertEqual(parsed[0]["anchor"], "section-1")
        self.assertEqual(parsed[1]["anchor"], "section-2")

    async def test_tool_profiles_filter_visible_tools_cleanly(self) -> None:
        srv_full = CompatSolveMCP(policy="strict", tool_profile="full")
        full_names = {t.name for t in await srv_full.list_tools()}
        self.assertTrue(STRICT_ADMIN_TOOLS.issubset(full_names))
        self.assertTrue(CORE_TOOL_PROFILE.issubset(full_names))

        srv_core = CompatSolveMCP(policy="standard", tool_profile="core")
        core_names = {t.name for t in await srv_core.list_tools()}
        self.assertEqual(core_names, CORE_TOOL_PROFILE)
        self.assertTrue(core_names.isdisjoint(STRICT_ADMIN_TOOLS))

        srv_std_full = CompatSolveMCP(policy="standard", tool_profile="full")
        std_full_names = {t.name for t in await srv_std_full.list_tools()}
        self.assertTrue(std_full_names.isdisjoint(STRICT_ADMIN_TOOLS))
        self.assertEqual(std_full_names, full_names - STRICT_ADMIN_TOOLS)

    async def test_standard_policy_enforces_checkpoint_and_rollback_without_grant(self) -> None:
        from omp_platform.checks.init_run import init_run

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "demo-run"
            init_run(
                run_dir,
                mode="resume",
                decision="test standard policy",
                deliverables=["receipt"],
                time_model="steady",
                with_reviews=False,
                policy_mode="standard",
            )
            self.assertEqual(
                json.loads((run_dir / ".evidence" / "run.json").read_text(encoding="utf-8"))["policy_mode"],
                "standard",
            )

            # 1. Strict policy still blocks without grant
            node_strict = _DummyNode(0.5)
            tx_strict = ApprovedTransaction(
                run_dir,
                step_id="execute_solve",
                capability="fluent-write",
                checkpoint_adapter=_InMemoryCheckpoint(node_strict),
                policy_mode="strict",
            )
            with self.assertRaises(TransactionBlocked):
                tx_strict.execute(node_strict, 0.3, target="urf.p", reason="test", idempotency_key="k-strict")
            self.assertEqual(node_strict.value, 0.5)

            # 2. Standard policy STILL blocks if checkpoint adapter is missing (hard safety floor!)
            node_no_cp = _DummyNode(0.5)
            tx_no_cp = ApprovedTransaction(
                run_dir,
                step_id="execute_solve",
                capability="fluent-write",
                checkpoint_adapter=None,
                policy_mode="standard",
            )
            with self.assertRaises(TransactionBlocked):
                tx_no_cp.execute(node_no_cp, 0.3, target="urf.p", reason="test", idempotency_key="k-nocp")
            self.assertEqual(node_no_cp.value, 0.5)

            # 3. Standard policy commits with checkpoint + readback + receipt without grant
            node_ok = _DummyNode(0.5)
            cp_ok = _InMemoryCheckpoint(node_ok)
            tx_ok = ApprovedTransaction(
                run_dir,
                step_id="execute_solve",
                capability="fluent-write",
                checkpoint_adapter=cp_ok,
                policy_mode="standard",
            )
            result = tx_ok.execute(node_ok, 0.3, target="urf.p", reason="test", idempotency_key="k-ok")
            self.assertEqual(result.verdict, "EVIDENCE-COMPLETE")
            self.assertEqual(result.receipt["policy_mode"], "standard")
            self.assertTrue((run_dir / result.receipt_path).is_file())
            self.assertEqual(node_ok.value, 0.3)
            self.assertEqual(cp_ok.armed, 1)

            # 4. Standard policy rolls back automatically on readback mismatch
            node_bad = _DummyNode(0.5)
            node_bad.fail_readback = True
            cp_bad = _InMemoryCheckpoint(node_bad)
            tx_bad = ApprovedTransaction(
                run_dir,
                step_id="execute_solve",
                capability="fluent-write",
                checkpoint_adapter=cp_bad,
                policy_mode="standard",
            )
            with self.assertRaises(TransactionFailed):
                tx_bad.execute(node_bad, 0.2, target="urf.p", reason="test", idempotency_key="k-bad")
            self.assertEqual(cp_bad.restored, 1)
            self.assertEqual(node_bad.value, 0.5)

    async def test_standard_caller_cannot_downgrade_strict_run(self) -> None:
        from omp_platform.checks.init_run import init_run

        with tempfile.TemporaryDirectory() as td:
            strict_dir = Path(td) / "formal-strict-run"
            init_run(
                strict_dir,
                mode="resume",
                decision="formal run",
                deliverables=["receipt"],
                time_model="steady",
                with_reviews=False,
                policy_mode="strict",
            )
            node = _DummyNode(0.5)
            tx = ApprovedTransaction(
                strict_dir,
                step_id="execute_solve",
                capability="fluent-write",
                checkpoint_adapter=_InMemoryCheckpoint(node),
                policy_mode="standard",
            )
            with self.assertRaises(TransactionBlocked):
                tx.execute(node, 0.3, target="urf.p", reason="downgrade attempt", idempotency_key="k-downgrade")
            self.assertEqual(node.value, 0.5)

    async def test_profile_hidden_takes_priority_over_phase_hidden(self) -> None:
        srv = CompatSolveMCP(policy="standard", tool_profile="core")
        srv._workflow_phase = "inspect"
        result = await srv.call_tool("create_run", {})
        payload = json.loads(result.content[0].text)
        self.assertEqual(payload["error_code"], "profile_tool_hidden")


if __name__ == "__main__":
    unittest.main()
