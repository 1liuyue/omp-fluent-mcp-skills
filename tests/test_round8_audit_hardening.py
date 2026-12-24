"""Round 8 audit hardening regression tests (SEC-01..04, CFD-01..04, QA-02)."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.geometry import features as geom_features
from omp_platform.meshing.h5_audit import audit_mesh_h5
from omp_platform.physics.scales import operating_scales
from omp_platform.post.cff_reader import extract_wall_yplus_stats
from omp_platform.post.regional_balance import thermal_balance
from omp_platform.project import init_project, init_project_run
from omp_platform.security import (
    OobAuthError,
    PathSecurityError,
    atomic_copy_file,
    compute_approval_hmac,
    verify_oob_approval,
)
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.server import OmpMcpServer


class TestRound8AuditHardening(unittest.TestCase):
    def test_sec01_cli_issued_at_and_token_nonce_and_ttl_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-sec01"
            store = RunStore(run_dir)
            store.init_run(decision="sec01")
            run_id = str(store.get_run_meta(flush_projections=False)["run_id"])
            prop = store.propose_grant(scope="write-approved", allow_actions=["mesh", "solve", "deliver"])
            nonce = str(prop["challenge_nonce"])
            secret = "round8-test-secret-0123456789"
            now_ts = int(time.time())
            tok_nonce = "replay-nonce-42"

            # 1. Valid timestamped + nonce-bound HMAC token works via CLI
            valid_tok = compute_approval_hmac(
                secret,
                action="grant_approve",
                target_id=nonce,
                actor="lead-eng",
                run_id=run_id,
                nonce=tok_nonce,
                issued_at=now_ts,
            )
            with mock.patch.dict(
                os.environ,
                {"OMP_FLUENT_APPROVAL_SECRET": secret, "OMP_FLUENT_REQUIRE_HMAC_TTL": "1"},
                clear=False,
            ):
                rc = cli_main(
                    [
                        "grant",
                        "approve",
                        str(run_dir),
                        "--nonce",
                        nonce,
                        "--grantor",
                        "lead-eng",
                        "--approval-token",
                        valid_tok,
                        "--token-nonce",
                        tok_nonce,
                        "--issued-at",
                        str(now_ts),
                    ]
                )
                self.assertEqual(rc, 0)

                # 2. Missing --issued-at is rejected when OMP_FLUENT_REQUIRE_HMAC_TTL=1
                with self.assertRaises(OobAuthError) as ctx_missing:
                    verify_oob_approval(
                        action="gate_approve",
                        target_id="delivery:PASS",
                        actor="lead-eng",
                        run_id=run_id,
                        approval_token="deadbeef",
                    )
                self.assertEqual(ctx_missing.exception.code, "approval_timestamp_required")

                # 3. Expired --issued-at is rejected via CLI gate approve
                old_ts = now_ts - 7200
                old_tok = compute_approval_hmac(
                    secret,
                    action="gate_approve",
                    target_id="delivery:PASS",
                    actor="lead-eng",
                    run_id=run_id,
                    nonce=tok_nonce,
                    issued_at=old_ts,
                )
                buf = io.StringIO()
                with mock.patch("sys.stderr", buf):
                    rc_exp = cli_main(
                        [
                            "gate",
                            "approve",
                            str(run_dir),
                            "--gate",
                            "delivery",
                            "--verdict",
                            Verdict.PASS.value,
                            "--reviewer",
                            "lead-eng",
                            "--reason",
                            "expired test",
                            "--approval-token",
                            old_tok,
                            "--token-nonce",
                            tok_nonce,
                            "--issued-at",
                            str(old_ts),
                        ]
                    )
                self.assertNotEqual(rc_exp, 0)

    def test_sec02_geometry_prepare_and_l5_write_freeze_and_grant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = init_project(root, "sec02-proj")
            run_dir = Path(init_project_run(proj["project_dir"], decision="sec02")["run_dir"])
            store = RunStore(run_dir)
            step = root / "part.step"
            step.write_text("ISO-10303-21;\n#1=MANIFOLD_SOLID_BREP('pipe',#2);\nEND-ISO-10303-21;\n", encoding="utf-8")

            # Project-bound run with frozen spec requires mesh grant for geometry_prepare
            store.set_kv("spec_snapshot_sha256", "a" * 64)
            srv = OmpMcpServer(allowed_roots=[root], backend_mode="fake")
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "mesh"})
            denied = srv.call_tool("geometry_prepare", {"run_dir": str(run_dir), "step_path": str(step)})
            self.assertEqual(denied["error_code"], "permission_denied")

            # Standalone run with unresolved transaction freezes geometry_prepare and L5 tools
            standalone = root / "standalone-run"
            srv.call_tool("create_run", {"run_dir": str(standalone), "decision": "freeze"})
            sstore = RunStore(standalone)
            tx, _ = sstore.begin_transaction(
                idempotency_key="idem-broken",
                layer="solve",
                preview_sha256="b" * 64,
                request={"iterations": 5},
            )
            sstore.finalize_transaction(
                tx_id=tx["tx_id"],
                status="unknown-interrupted",
                error={"code": "simulated_power_loss"},
            )

            srv.call_tool("set_workflow_phase", {"run_dir": str(standalone), "layer": "mesh"})
            gp_frozen = srv.call_tool("geometry_prepare", {"run_dir": str(standalone), "step_path": str(step)})
            self.assertEqual(gp_frozen["error_code"], "writes_frozen_interrupted")

            srv.call_tool("set_workflow_phase", {"run_dir": str(standalone), "layer": "deliver"})
            for tool, extra in (
                ("figure_render", {"figure_id": "f1"}),
                ("report_build", {}),
                ("approve_gate", {"gate_id": "inputs", "verdict": Verdict.EVIDENCE_COMPLETE.value, "reason": "test"}),
            ):
                res = srv.call_tool(tool, {"run_dir": str(standalone), **extra})
                self.assertEqual(res["error_code"], "writes_frozen_interrupted", f"Expected freeze on {tool}")

    def test_sec03_features_uses_minimal_env_and_strips_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            step = root / "valid.step"
            step.write_text(
                "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
                "#1=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
                "#2=MANIFOLD_SOLID_BREP('fluid',#3);\n"
                "ENDSEC;\nEND-ISO-10303-21;\n",
                encoding="utf-8",
            )
            fake_exe = root / "freecadcmd.exe"
            fake_exe.write_text("stub", encoding="utf-8")

            captured_env: dict[str, str] = {}

            def fake_run(cmd, *, env=None, **kwargs):
                captured_env.update(env or {})
                proc = mock.Mock()
                proc.returncode = 1
                proc.stdout = b""
                return proc

            with (
                mock.patch.dict(
                    os.environ,
                    {"OPENAI_API_KEY": "sk-secret", "OMP_FLUENT_APPROVAL_SECRET": "top-secret"},
                    clear=False,
                ),
                mock.patch.object(geom_features.subprocess, "run", side_effect=fake_run),
            ):
                res = geom_features.inspect_fluid(step, fake_exe, {})
            self.assertEqual(res["status"], "blocked")
            self.assertEqual(captured_env.get("OMP_STEP_INPUT"), str(step.resolve()))
            self.assertNotIn("OPENAI_API_KEY", captured_env)
            self.assertNotIn("OMP_FLUENT_APPROVAL_SECRET", captured_env)

    def test_sec04_atomic_copy_refuses_symlink_and_grant_refuses_future_clock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Future grant created_utc refused
            run_dir = root / "run-future"
            store = RunStore(run_dir)
            store.init_run(decision="future-clock")
            prop = store.propose_grant(scope="write-approved", allow_actions=["solve"])
            future_utc = (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
            with store._connect(write=True) as conn:
                conn.execute("UPDATE grants SET created_utc = ? WHERE grant_id = ?", (future_utc, prop["grant_id"]))
            with self.assertRaises(RunStoreError):
                store.approve_grant_oob(nonce=str(prop["challenge_nonce"]), grantor="human")

            # 2. atomic_copy_file refuses symlink destination (if OS permits creating symlinks)
            src = root / "src.txt"
            src.write_text("hello", encoding="utf-8")
            victim = root / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            link = root / "dst_link.txt"
            try:
                os.symlink(victim, link)
            except (OSError, NotImplementedError):
                return
            with self.assertRaises(PathSecurityError):
                atomic_copy_file(src, link)
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    @unittest.skipUnless(importlib.util.find_spec("h5py") is not None, "h5py not installed")
    def test_cfd01_h5_audit_fails_closed_on_nan_or_inf_coords(self) -> None:
        import h5py  # type: ignore[import-not-found]

        with tempfile.TemporaryDirectory() as tmp:
            mesh_path = Path(tmp) / "bad_coords.msh.h5"
            with h5py.File(mesh_path, "w") as hf:
                coords = np.array([[0.0, 0.0, 0.0], [1.0, float("nan"), 0.0], [2.0, 1.0, 0.5]], dtype=np.float64)
                hf.create_dataset("meshes/1/nodes/coords/1", data=coords)
            res = audit_mesh_h5(mesh_path, declared_unit="m")
            self.assertEqual(res["verdict"], Verdict.FAIL.value)
            self.assertEqual(res["non_finite_coord_count"], 1)
            self.assertIsNone(res["bbox_raw"])
            self.assertEqual(res.get("reason"), "non_finite_coordinates_detected")
            self.assertIn("PF-MESH-NONFINITE-COORDS", res["pitfalls"])

    @unittest.skipUnless(importlib.util.find_spec("h5py") is not None, "h5py not installed")
    def test_cfd02_wall_yplus_no_matching_walls_returns_none(self) -> None:
        import h5py  # type: ignore[import-not-found]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cas = root / "no_wall.cas.h5"
            dat = root / "no_wall.dat.h5"
            with h5py.File(cas, "w") as f:
                topo = f.create_group("meshes/1/faces/zoneTopology")
                topo.create_dataset("name", data=np.array([b"inlet_a"]))
                topo.create_dataset("minId", data=np.array([1]))
                topo.create_dataset("maxId", data=np.array([5]))
                topo.create_dataset("zoneType", data=np.array([4]))  # velocity-inlet, not wall (3)
            with h5py.File(dat, "w") as f:
                gy = f.create_group("results/1/phase-1/faces/SV_WALL_YPLUS")
                dy = gy.create_dataset("1", data=np.array([0.5, 1.0, 2.0, 3.0, 4.0]))
                dy.attrs["minId"] = np.array([1])
            yp = extract_wall_yplus_stats(cas, dat)
            self.assertIsNone(yp["overall"])
            self.assertEqual(yp["wall_zone_count"], 0)
            self.assertEqual(yp["zones"], {})
            self.assertEqual(yp.get("reason"), "no_matching_wall_zones")

    def test_cfd03_regional_balance_tolerates_floating_point_ulp(self) -> None:
        contract = {
            "regions": {
                "solid": {
                    "kind": "solid",
                    "volume_m3": 0.002,
                }
            },
            "boundaries": {
                "outer": {"region": "solid", "kind": "wall"},
            },
            "bindings": {
                "outer": {"zone": "outer"},
            },
            "interfaces": {},
            "sources": {
                "heater": {"kind": "energy", "region": "solid", "power_density_w_m3": 500.0},
            },
            "metrics": {
                "q_total": {"scope": "region", "reduction": "integral", "role": "solid", "field": "source_power_w"},
            },
            "tolerances": {
                "energy_balance_abs_tol_w": 0.01,
                "energy_balance_rel_tol": 0.01,
                "energy_reference_w": 1.0,
            },
        }
        sample = {
            "regions": {"solid": {"volume_m3": 0.002, "min_k": 300.0, "max_k": 310.0, "volume_average_k": 305.0}},
            "boundaries": {"outer": {"heat_rate_w": -1.0}},
            "interfaces": {},
            # 1e-13 perturbation should be accepted by math.isclose(rel_tol=1e-9, abs_tol=1e-12)
            "metrics": {"q_total": 1.0 + 1e-13},
        }
        res = thermal_balance(contract, sample)
        self.assertEqual(res["overall_verdict"], MECHANICAL_MAX_VERDICT.value)

        # Material mismatch must still raise
        sample["metrics"]["q_total"] = 1.05
        with self.assertRaises(ValueError):
            thermal_balance(contract, sample)

    def test_cfd04_laminar_regime_flag_and_physics_check_thermal_params(self) -> None:
        lam = operating_scales(velocity_m_s=0.05, length_m=0.02, density_kg_m3=1.2, viscosity_pa_s=1.8e-5)
        self.assertEqual(lam["flow_regime"], "laminar")
        self.assertTrue(lam["turbulent_correlation_warning"])

        turb = operating_scales(velocity_m_s=5.0, length_m=0.2, density_kg_m3=1.2, viscosity_pa_s=1.8e-5)
        self.assertEqual(turb["flow_regime"], "turbulent")
        self.assertFalse(turb["turbulent_correlation_warning"])

        srv = OmpMcpServer(backend_mode="fake")
        res = srv.call_tool(
            "physics_check",
            {
                "velocity_m_s": 1.0,
                "length_m": 0.5,
                "density_kg_m3": 1.2,
                "viscosity_pa_s": 1.8e-5,
                "speed_of_sound_m_s": 340.0,
                "delta_density_kg_m3": 0.15,
                "gravity_m_s2": 9.81,
                "specific_heat_j_kg_k": 1005.0,
                "thermal_conductivity_w_m_k": 0.026,
            },
        )
        self.assertEqual(res["status"], "ok")
        scales = res["scales"]
        self.assertIn("richardson", scales)
        self.assertIn("buoyancy_regime", scales)
        self.assertIn("prandtl", scales)
        self.assertAlmostEqual(scales["prandtl"], 1.8e-5 * 1005.0 / 0.026, places=4)

    def test_qa02_architecture_guardrail_detects_raw_os_environ_in_subprocess(self) -> None:
        script_path = Path(__file__).resolve().parents[1] / "scripts" / "check_architecture.py"
        spec = importlib.util.spec_from_file_location("check_architecture_mod", script_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        bad_expr = ast.parse("{**os.environ, 'X': '1'}", mode="eval").body
        safe_expr = ast.parse("build_minimal_env(extra={'X': '1'})", mode="eval").body
        self.assertTrue(mod._expr_references_os_environ(bad_expr))
        self.assertFalse(mod._expr_references_os_environ(safe_expr))


if __name__ == "__main__":
    unittest.main()
