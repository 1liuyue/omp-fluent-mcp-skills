"""P4 tests for the 29-tool layered MCP surface, tool annotations, approve_gate bounds, and v242-sp0 profile."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.store import RunStore
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.catalog import TOOL_CATALOG
from pyfluent_mcp_compat.profile import generate_profile, profile_status, verify_profile
from pyfluent_mcp_compat.server import OmpMcpServer

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS_PATH = ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "expected-tools.json"
DEP_GRAPH_PATH = ROOT / "docs" / "architecture" / "tool-dependency-graph.json"


class TestP4Mcp29ToolsAndProfile(unittest.TestCase):
    def test_29_tools_surface_pure_annotations_and_blackbox_parity(self) -> None:
        self.assertEqual(len(TOOL_CATALOG), 29)
        srv = OmpMcpServer(backend_mode="fake")
        listed = srv.list_tools()
        self.assertEqual(len(listed), 29)

        expected = json.loads(EXPECTED_TOOLS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(expected["tool_count"], 29)
        self.assertEqual(
            [(t["name"], t["annotations"]) for t in listed],
            [(t["name"], t["annotations"]) for t in expected["tools"]],
        )
        dep_graph = json.loads(DEP_GRAPH_PATH.read_text(encoding="utf-8"))
        self.assertEqual(dep_graph["tool_count"], 29)

        # Verify pure annotation rule: cleanup_run is the only destructive tool
        destructive = [t["name"] for t in listed if t["annotations"]["destructiveHint"]]
        self.assertEqual(destructive, ["cleanup_run"])

    def test_l0_to_l5_tools_dispatch_and_self_approval_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "p4-run"
            srv = OmpMcpServer(allowed_roots=[root], backend_mode="fake")

            # L0 read-only tools work before any run exists
            probe = srv.call_tool("env_probe", {})
            self.assertEqual(probe["tool_count"], 29)
            mem_l1 = srv.call_tool("memory_query", {"mode": "l1", "stage": "L2", "query": "y+"})
            self.assertEqual(mem_l1["status"], "ok")
            self.assertGreaterEqual(len(mem_l1["items"]), 1)
            pf = srv.call_tool("memory_query", {"mode": "pitfalls", "error_text": "pm/boundaries"})
            self.assertEqual(pf["items"][0]["id"], "omp-public/pitfalls/PF-FLUX-PM-BOUNDARIES")

            # L1 physics_check & create_run
            phys = srv.call_tool(
                "physics_check",
                {"velocity_m_s": 5.0, "length_m": 0.2, "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5},
            )
            self.assertEqual(phys["status"], "ok")
            self.assertGreater(phys["scales"]["reynolds"], 50000)

            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "p4 integration"})

            # L2 geometry_audit (read-only works in frame!) & geometry_prepare (blocked in frame, works in mesh)
            step = root / "part.step"
            step.write_text("ISO-10303-21;\n#1=MANIFOLD_SOLID_BREP('流道',#2);\nEND-ISO-10303-21;\n", encoding="utf-8")
            ga = srv.call_tool("geometry_audit", {"step_path": str(step)})
            self.assertEqual(ga["verdict"], Verdict.FAIL.value)
            self.assertIn("PF-MESH-NONASCII-STEP", ga["pitfalls"])

            gp_blk = srv.call_tool("geometry_prepare", {"run_dir": str(run_dir), "step_path": str(step)})
            self.assertEqual(gp_blk["error_code"], "layer_blocked")

            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "mesh"})
            gp_ok = srv.call_tool("geometry_prepare", {"run_dir": str(run_dir), "step_path": str(step)})
            self.assertEqual(gp_ok["status"], "ok")
            self.assertGreater(gp_ok["replaced_bytes"], 0)

            # L4 read-only tools work cross-layer
            fe = srv.call_tool("field_extract", {"values": [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], "sample_limit": 1})
            self.assertEqual(fe["sample"]["sample"], [[1.0, 2.0, 3.0]])
            va = srv.call_tool("validation_audit", {"mode": "yplus", "yplus_values": [0.4, 0.7, 0.9]})
            self.assertEqual(va["verdict"], Verdict.EVIDENCE_COMPLETE.value)

            # L5 approve_gate forbids Physical PASS self-approval, allows EVIDENCE-COMPLETE
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})
            no_pass = srv.call_tool(
                "approve_gate",
                {"run_dir": str(run_dir), "gate_id": "inputs", "verdict": Verdict.PASS.value, "reason": "self"},
            )
            self.assertEqual(no_pass["error_code"], "self_approval_forbidden")

            ok_ec = srv.call_tool(
                "approve_gate",
                {
                    "run_dir": str(run_dir),
                    "gate_id": "inputs",
                    "verdict": Verdict.EVIDENCE_COMPLETE.value,
                    "reason": "verified",
                },
            )
            self.assertEqual(ok_ec["status"], "ok")
            self.assertEqual(ok_ec["gate"]["verdict"], Verdict.EVIDENCE_COMPLETE.value)

            # Out-of-band CLI gate approve CAN issue Physical PASS
            rc_pass = cli_main(
                [
                    "gate",
                    "approve",
                    str(run_dir),
                    "--gate",
                    "delivery",
                    "--verdict",
                    Verdict.PASS.value,
                    "--reviewer",
                    "lead-engineer",
                    "--reason",
                    "physical checks verified",
                ]
            )
            self.assertEqual(rc_pass, 0)
            gates_after = {g["gate_id"]: g["verdict"] for g in RunStore(run_dir).list_gates()}
            self.assertEqual(gates_after["delivery"], Verdict.PASS.value)

            # figure_render accepts preset parameter cleanly
            fr = srv.call_tool(
                "figure_render",
                {
                    "run_dir": str(run_dir),
                    "figure_id": "fig_demo",
                    "template": "geometry_locator_sections",
                    "preset": "sci-double-col",
                    "backend": "auto",
                },
            )
            self.assertIn(fr["status"], {"unavailable", "recipe_ready"})

            # L5 distill_pitfall refuses non-candidates directory
            bad_dp = srv.call_tool(
                "distill_pitfall",
                {
                    "run_dir": str(run_dir),
                    "candidates_dir": str(root / "pitfalls"),
                    "title": "Escape",
                    "solver_type": "pressure-based",
                    "turbulence": "sst-k-omega",
                    "error_code": "ESC",
                    "symptom_pattern": "esc",
                    "minimal_fix": "fix",
                    "verified_result": "ok",
                    "evidence_ref": "tx-1",
                },
            )
            self.assertEqual(bad_dp["error_code"], "path_security_error")

            # L5 distill_pitfall writes only to quarantine candidates_dir
            cand_dir = root / "candidates"
            dp = srv.call_tool(
                "distill_pitfall",
                {
                    "run_dir": str(run_dir),
                    "candidates_dir": str(cand_dir),
                    "title": "Test pitfall",
                    "solver_type": "pressure-based",
                    "turbulence": "sst-k-omega",
                    "error_code": "TEST_ERR",
                    "symptom_pattern": "test_err",
                    "minimal_fix": "Adjust URF.",
                    "verified_result": "Converged.",
                    "evidence_ref": "tx-1",
                },
            )
            self.assertEqual(dp["status"], "quarantined")

            # L5 cleanup_run dry_run=False requires active out-of-band grant
            cln_denied = srv.call_tool("cleanup_run", {"run_dir": str(run_dir), "dry_run": False})
            self.assertEqual(cln_denied["error_code"], "permission_denied")

            # L3 recover_tx requires active out-of-band grant
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            rec_denied = srv.call_tool(
                "recover_tx",
                {"run_dir": str(run_dir), "tx_id": "tx-1", "resolution": "mark-aborted", "operator": "human"},
            )
            self.assertEqual(rec_denied["error_code"], "permission_denied")

            # Flat signature helper exposes exact parameter names for MCPServer
            from pyfluent_mcp_compat.server import _build_flat_signature

            sig = _build_flat_signature(TOOL_CATALOG[0].parameters)
            self.assertIn("config_path", sig.parameters)
            self.assertNotIn("kwargs", sig.parameters)

    def test_mcp_v2_server_tools_legacy_client_and_skills_delivery(self) -> None:
        import contextlib
        import io
        import warnings

        from pyfluent_mcp_compat.server import build_mcp_app
        from pyfluent_mcp_compat.skills_ext import build_skills_extensions, resolve_default_skills_root

        # 1. Bundled skills take precedence over repo skills when present; missing dir warns on stderr
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            bundled = troot / "_bundled_skills"
            repo_sk = troot / "skills"
            bundled.mkdir()
            repo_sk.mkdir()
            self.assertEqual(resolve_default_skills_root(bundled_root=bundled, repo_root=repo_sk), bundled)
            self.assertEqual(resolve_default_skills_root(bundled_root=troot / "missing", repo_root=repo_sk), repo_sk)

            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                exts = build_skills_extensions(troot / "does-not-exist")
            self.assertEqual(exts, [])
            self.assertIn("WARNING: skills directory not found", err_buf.getvalue())

        try:
            import anyio
            from mcp.client import Client
            from mcp.extensions.skills.client import SkillsClient, SkillsClientExtension
        except ImportError as exc:
            self.skipTest(
                'MCP Python SDK v2.4+ with [skills] extra not installed '
                '(install via `pip install "mcp[skills]>=2.4,<3"`): '
                f"{exc}"
            )

        # 2. Building MCPServer with 29 tools emits zero deprecation warnings
        srv = OmpMcpServer(backend_mode="fake")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            app = build_mcp_app(srv, skills_root=ROOT / "skills")
        dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        self.assertEqual(dep_warnings, [], f"Unexpected deprecation warnings: {[str(w.message) for w in dep_warnings]}")

        async def _verify_protocol() -> None:
            # 3. Legacy client (no SkillsClientExtension) lists & calls 29 tools normally
            async with Client(app) as legacy_client:
                listed = await legacy_client.list_tools()
                self.assertEqual(len(listed.tools), 29)
                by_name = {t.name: t for t in listed.tools}
                self.assertEqual(set(by_name.keys()), {s.name for s in TOOL_CATALOG})
                for spec in TOOL_CATALOG:
                    ann = by_name[spec.name].annotations
                    self.assertIsNotNone(ann)
                    self.assertEqual(ann.read_only_hint, spec.read_only_hint)
                    self.assertEqual(ann.destructive_hint, spec.destructive_hint)

                call_res = await legacy_client.call_tool("env_probe", {})
                self.assertFalse(call_res.is_error)
                payload = json.loads(call_res.content[0].text)
                self.assertEqual(payload["tool_count"], 29)

            # 4. Skills-enabled client lists 4 skills with SHA-256 digests and reads SKILL.md & references
            async with Client(app, extensions=[SkillsClientExtension()]) as skills_client:
                sc = SkillsClient(skills_client)
                sk_res = await sc.list_skills()
                names = {s.name for s in sk_res.skills}
                self.assertEqual(
                    names,
                    {
                        "ansys-license-recovery",
                        "fluent-data-offline",
                        "fluent-sim-flow",
                        "journal-figure",
                    },
                )
                for s in sk_res.skills:
                    self.assertTrue(bool(s.description))
                    self.assertGreaterEqual(len(s.resources), 1)
                    for r in s.resources:
                        self.assertTrue(str(r.digest).startswith("sha256:"))

                fsf = next(s for s in sk_res.skills if s.name == "fluent-sim-flow")
                self.assertEqual(len(fsf.resources), 15)  # SKILL.md + 14 references

                skill_md = await skills_client.read_resource("skill://fluent-sim-flow/SKILL.md")
                self.assertIn("fluent-sim-flow", skill_md.contents[0].text)

                ref_md = await skills_client.read_resource("skill://fluent-sim-flow/references/meshing.md")
                self.assertIn("fluent-watertight-polyhexcore", ref_md.contents[0].text)

        anyio.run(_verify_protocol)

    def test_v242_sp0_profile_generate_verify_status_and_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "v242-sp0"
            exp_copy = Path(tmp) / "expected-tools.json"
            exp_copy.write_text(EXPECTED_TOOLS_PATH.read_text(encoding="utf-8"), encoding="utf-8")

            gen = generate_profile(out_dir, expected_tools_path=exp_copy, build_id="10192")
            lock_path = Path(gen["lock_path"])
            self.assertTrue(lock_path.is_file())
            self.assertEqual(gen["profile"]["compatibility"]["official_support"], "unsupported-below-sp05")

            st = profile_status(lock_path)
            self.assertTrue(st["exists"])
            self.assertEqual(st["profile_id"], "fluent-242-sp0-host")

            ver_ok = verify_profile(lock_path, expected_tools_path=exp_copy)
            self.assertEqual(ver_ok["verdict"], Verdict.EVIDENCE_COMPLETE.value)

            # Template example cannot pass as verified host profile
            tmpl_path = ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "profile-lock.example.json"
            ver_tmpl = verify_profile(tmpl_path, expected_tools_path=exp_copy)
            self.assertEqual(ver_tmpl["verdict"], Verdict.FAIL.value)

            # Mutating expected-tools triggers profile_hash_drift
            exp_copy.write_text('{"drifted": true}\n', encoding="utf-8")
            ver_drift = verify_profile(lock_path, expected_tools_path=exp_copy)
            self.assertEqual(ver_drift["verdict"], Verdict.FAIL.value)
            self.assertEqual(ver_drift["reason"], "profile_hash_drift")

            # CLI profile generate & status
            self.assertEqual(
                cli_main(["profile", "generate", "--out-dir", str(out_dir), "--expected-tools", str(exp_copy)]),
                0,
            )
            self.assertEqual(cli_main(["profile", "status", "--lock-path", str(lock_path)]), 0)

            # Corrupt profile-lock.json returns valid=False without crashing
            lock_path.write_text("{corrupt", encoding="utf-8")
            bad_st = profile_status(lock_path)
            self.assertTrue(bad_st["exists"])
            self.assertFalse(bad_st["valid"])

    def test_phase1_security_hardening_regressions(self) -> None:
        import os
        from unittest import mock

        from omp_fluent_mcp.config import merge_update_config
        from pyfluent_mcp_compat.backends.pyfluent_backend import UnavailableFluentBackend
        from pyfluent_mcp_compat.server import resolve_default_allowed_roots

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            run_dir = ws / "sec-run"

            # 1. resolve_default_allowed_roots: env -> config.toml -> cwd
            cfg_path = root / "config.toml"
            merge_update_config(config_path=cfg_path, updates={"workspace_root": str(ws)})
            with mock.patch.dict(os.environ, {"OMP_FLUENT_ALLOWED_ROOTS": ""}, clear=False):
                self.assertEqual(resolve_default_allowed_roots(config_path=cfg_path), [ws.resolve()])

            extra_root = root / "extra"
            extra_root.mkdir()
            env_val = f"{ws}{os.pathsep}{extra_root}"
            with mock.patch.dict(os.environ, {"OMP_FLUENT_ALLOWED_ROOTS": env_val}, clear=False):
                self.assertEqual(
                    resolve_default_allowed_roots(config_path=cfg_path),
                    [ws.resolve(), extra_root.resolve()],
                )

            # 2. approve_gate rejects FAIL-ACCEPTED self-approval as well as Physical PASS
            srv = OmpMcpServer(allowed_roots=[ws], backend_mode="fake")
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "sec-test"})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})
            no_fa = srv.call_tool(
                "approve_gate",
                {
                    "run_dir": str(run_dir),
                    "gate_id": "delivery",
                    "verdict": Verdict.FAIL_ACCEPTED.value,
                    "reason": "self-accept",
                },
            )
            self.assertEqual(no_fa["error_code"], "self_approval_forbidden")

            # 3. cfd_transaction forbids simulate_crash_after_apply on non-fake/production backend mode
            prod_srv = OmpMcpServer(allowed_roots=[ws], backend=UnavailableFluentBackend())
            prod_srv.backend_mode = "pyfluent"
            prod_srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            prev = prod_srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": {"iterations": 1}})
            blocked_fi = prod_srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "fi-test-1",
                    "patch": {"iterations": 1},
                    "preview_sha256": prev["preview_sha256"],
                    "simulate_crash_after_apply": True,
                },
            )
            self.assertEqual(blocked_fi["error_code"], "fault_injection_forbidden")


if __name__ == "__main__":
    unittest.main()
