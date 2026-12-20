"""P1 tests for SpecCompiler, streaming post-processing, math/audit kernels, recovery, and config."""
from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

from omp_fluent_mcp.config import load_config, merge_update_config
from omp_platform.geometry import audit_step_file, clean_step_non_ascii
from omp_platform.meshing import audit_mesh_h5, evaluate_mesh_quality
from omp_platform.physics import (
    audit_yplus,
    compare_field_coverage,
    compute_gci,
    operating_scales,
)
from omp_platform.post import (
    IncrementalTranscriptReader,
    finite_stats,
    sample_vector_rows,
)
from omp_platform.recovery import RecoveryConfig, RecoveryStateMachine
from omp_platform.tx import (
    check_spec_drift,
    freeze_spec_snapshot,
    precheck_transaction,
    reconcile_post_solve,
)
from omp_platform.verdicts import Verdict


class TestSpecCompiler(unittest.TestCase):
    def test_freeze_drift_precheck_and_reconcile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec_path = root / "project.json"
            run_dir = root / "run_001"
            spec = {
                "regime": {"energy": False, "compressible": False, "turbulent": True},
                "fluid": {"density_kg_m3": 1.2},
                "inlet_boundary": "inlet",
                "target_mass_flow_kg_s": 0.6,
                "target_heat_load_w": 500.0,
                "tolerances": {
                    "mass_flow_rel_tol": 0.02,
                    "mass_balance_rel_tol": 0.001,
                    "energy_balance_rel_tol": 0.01,
                    "yplus_max": 5.0,
                },
            }
            spec_path.write_text(json.dumps(spec), encoding="utf-8")

            snap = freeze_spec_snapshot(spec_path, run_dir)
            self.assertTrue((run_dir / "input" / "spec-snapshot.json").is_file())
            self.assertFalse(check_spec_drift(spec_path, snap["spec_sha256"])["drifted"])

            # Mutate project.json -> drift detected
            spec_path.write_text(json.dumps({**spec, "target_mass_flow_kg_s": 0.9}), encoding="utf-8")
            drift = check_spec_drift(spec_path, snap["spec_sha256"])
            self.assertTrue(drift["drifted"])
            self.assertEqual(drift["reason"], "spec_drift")

            # Precheck blocks wrong velocity and suggests exact repair (0.6 / (1.2 * 0.1) = 5.0 m/s)
            bad = precheck_transaction(
                spec,
                {"boundary": "inlet", "velocity_m_s": 10.0},
                boundary_areas={"inlet": 0.1},
            )
            self.assertEqual(bad["overall_verdict"], Verdict.BLOCKED.value)
            self.assertEqual(len(bad["repairs"]), 1)
            self.assertAlmostEqual(bad["repairs"][0]["suggested_value"], 5.0, places=6)
            # Heat check is N/A in isothermal regime
            heat_check = [c for c in bad["checks"] if c["check"] == "heat_load_consistency"][0]
            self.assertEqual(heat_check["verdict"], Verdict.NOT_APPLICABLE.value)

            # Good velocity passes mechanical max verdict
            good = precheck_transaction(
                spec,
                {"boundary": "inlet", "velocity_m_s": 5.0},
                boundary_areas={"inlet": 0.1},
            )
            self.assertEqual(good["overall_verdict"], Verdict.EVIDENCE_COMPLETE.value)

            # Post-solve reconciliation: energy is N/A, mass & y+ met -> EVIDENCE-COMPLETE
            rec_ok = reconcile_post_solve(
                spec,
                {"mass_balance_rel_err": 1e-5, "yplus_max": 1.2},
            )
            self.assertEqual(rec_ok["overall_verdict"], Verdict.EVIDENCE_COMPLETE.value)

            # Missing y+ -> UNKNOWN (never silently passes)
            rec_unk = reconcile_post_solve(spec, {"mass_balance_rel_err": 1e-5})
            self.assertEqual(rec_unk["overall_verdict"], Verdict.UNKNOWN.value)

            # Wall-function spec with yplus_min must check yplus_min (not yplus_max)
            wf_spec = {
                **spec,
                "tolerances": {"yplus_min": 30.0, "yplus_max": 300.0},
            }
            rec_wf_fail = reconcile_post_solve(wf_spec, {"yplus_min": 2.0, "yplus_max": 120.0})
            self.assertEqual(rec_wf_fail["overall_verdict"], Verdict.FAIL.value)
            rec_wf_unk = reconcile_post_solve(wf_spec, {"yplus_max": 120.0})
            self.assertEqual(rec_wf_unk["overall_verdict"], Verdict.UNKNOWN.value)


class TestStreamingAndStats(unittest.TestCase):
    def test_sample_vector_rows_preserves_3d_components_at_limit_1(self) -> None:
        arr = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], dtype=np.float64)
        res = sample_vector_rows(arr, limit=1)
        self.assertEqual(res["sample"], [[1.0, 2.0, 3.0]])
        self.assertEqual(res["component_count"], 3)
        self.assertEqual(res["total"], 2)

        # Non-contiguous slice + NaN/Inf
        nc = np.array([[1.0, float("nan")], [float("inf"), 2.0], [3.0, 4.0]])[::2]
        res_nc = sample_vector_rows(nc, limit=2)
        self.assertEqual(res_nc["sample"], [[1.0, None], [3.0, 4.0]])
        self.assertEqual(res_nc["non_finite_in_sample"], 1)

        # Empty 2D array
        empty = np.empty((0, 3), dtype=np.float64)
        res_empty = sample_vector_rows(empty, limit=5)
        self.assertEqual(res_empty["sample"], [])
        self.assertEqual(res_empty["component_count"], 3)

        # List of numpy arrays must be JSON-serializable
        list_of_nd = [np.array([1.0, 2.0, 3.0]), np.array([4.0, 5.0, 6.0])]
        res_lnd = sample_vector_rows(list_of_nd, limit=1)
        self.assertEqual(res_lnd["sample"], [[1.0, 2.0, 3.0]])
        json.dumps(res_lnd)

    def test_finite_stats_chunked_and_mixed(self) -> None:
        arr = np.array([1.0, 2.0, 3.0, float("nan"), float("inf"), -float("inf")], dtype=np.float64)
        st = finite_stats(arr, chunk_size=2)
        self.assertEqual(st["count"], 6)
        self.assertEqual(st["finite_count"], 3)
        self.assertEqual(st["nan_count"], 1)
        self.assertEqual(st["inf_count"], 2)
        self.assertAlmostEqual(st["mean"], 2.0)

        mixed = [1.0, "bad", None, True, float("nan"), 3.0]
        st_m = finite_stats(mixed)
        self.assertEqual(st_m["finite_count"], 2)
        self.assertEqual(st_m["non_numeric_count"], 3)
        self.assertEqual(st_m["nan_count"], 1)
        self.assertAlmostEqual(st_m["mean"], 2.0)

        all_nan = np.array([float("nan")], dtype=np.float64)
        st_nan = finite_stats(all_nan)
        self.assertIsNone(st_nan["min"])
        self.assertIsNone(st_nan["mean"])

    def test_incremental_transcript_reader_gbk_split_and_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "fluent.trn"
            reader = IncrementalTranscriptReader(log, encoding="gbk")

            gbk_line = "  10 1.2e-03 网格检查完成\n".encode("gbk")
            # Write first half splitting a multi-byte GBK character
            split_idx = len(gbk_line) - 5
            log.write_bytes(gbk_line[:split_idx])
            r1 = reader.read_new_lines()
            self.assertEqual(r1["lines"], [])

            # Append remainder
            with log.open("ab") as fh:
                fh.write(gbk_line[split_idx:])
            r2 = reader.read_new_lines()
            self.assertEqual(r2["lines"], ["  10 1.2e-03 网格检查完成"])
            self.assertEqual(r2["last_iteration"], 10)
            self.assertFalse(r2["iteration_reset"])

            # Truncate file and restart iteration at 1 -> detects truncation + iteration reset
            log.write_bytes("  1 5.0e-01\n".encode("gbk"))
            r3 = reader.read_new_lines()
            self.assertTrue(r3["truncated_or_rotated"])
            self.assertTrue(r3["iteration_reset"])
            self.assertEqual(reader.reset_count, 1)


class TestPhysicsGeometryMeshingRecovery(unittest.TestCase):
    def test_operating_scales(self) -> None:
        sc = operating_scales(
            velocity_m_s=5.0,
            length_m=0.2,
            density_kg_m3=1.2,
            viscosity_pa_s=1.8e-5,
            area_m2=0.05,
        )
        self.assertAlmostEqual(sc["reynolds"], 1.2 * 5.0 * 0.2 / 1.8e-5, places=4)
        self.assertAlmostEqual(sc["mass_flow_kg_s"], 1.2 * 0.05 * 5.0, places=6)
        self.assertFalse(sc["compressible_warning"])
        self.assertGreater(sc["first_layer_height_m"], 0.0)

    def test_audit_yplus_mutually_exclusive_bands(self) -> None:
        vals = np.array([0.4, 0.8, 0.9, 1.0, 2.5, 12.0, 50.0, 400.0])
        res = audit_yplus(vals, wall_treatment="low_re")
        total_frac = sum(b["fraction"] for b in res["bands"].values())
        self.assertAlmostEqual(total_frac, 1.0, places=9)
        self.assertEqual(res["verdict"], Verdict.FAIL.value)

        good_low_re = audit_yplus(np.array([0.3, 0.5, 0.8, 0.9, 1.2]), wall_treatment="low_re")
        self.assertEqual(good_low_re["verdict"], Verdict.EVIDENCE_COMPLETE.value)

    def test_compute_gci_valid_and_out_of_range(self) -> None:
        # Exact second-order sequence: phi(h) = 10.0 + 1.0 * h^2, r=2
        valid = compute_gci(phi_coarse=14.0, phi_medium=11.0, phi_fine=10.25, r21=2.0, r32=2.0)
        self.assertEqual(valid["mode"], "gci_valid")
        self.assertEqual(valid["verdict"], Verdict.EVIDENCE_COMPLETE.value)
        self.assertAlmostEqual(valid["apparent_order_p"], 2.0, places=6)
        self.assertAlmostEqual(valid["phi_ext_21"], 10.0, places=6)

        # Order p = 3 > 2 -> must degrade to sensitivity_only + UNKNOWN
        high_p = compute_gci(phi_coarse=18.0, phi_medium=11.0, phi_fine=10.125, r21=2.0, r32=2.0)
        self.assertEqual(high_p["mode"], "sensitivity_only")
        self.assertEqual(high_p["verdict"], Verdict.UNKNOWN.value)
        self.assertIsNone(high_p["gci_fine_pct"])

        # Oscillatory -> sensitivity_only
        osc = compute_gci(phi_coarse=10.0, phi_medium=11.0, phi_fine=10.5, r21=1.5, r32=1.5)
        self.assertEqual(osc["reason"], "oscillatory_convergence")

        # Zero medium-fine difference -> distinct reason, not oscillatory
        zero_diff = compute_gci(phi_coarse=10.0, phi_medium=11.0, phi_fine=11.0, r21=1.5, r32=1.5)
        self.assertEqual(zero_diff["reason"], "zero_medium_fine_difference")

    def test_compare_field_coverage_f1_guards(self) -> None:
        # Missing ID -> FAIL
        r_miss = compare_field_coverage(["P1", "P2"], [{"id": "P1", "simulated": 1.0, "field": 1.0}])
        self.assertEqual(r_miss["verdict"], Verdict.FAIL.value)
        self.assertEqual(r_miss["reason"], "missing_planned_ids")

        # Duplicate ID -> FAIL
        r_dup = compare_field_coverage(
            ["P1"],
            [{"id": "P1", "simulated": 1.0, "field": 1.0}, {"id": "P1", "simulated": 1.0, "field": 1.0}],
        )
        self.assertEqual(r_dup["verdict"], Verdict.FAIL.value)
        self.assertEqual(r_dup["reason"], "duplicate_ids_detected")

        # Near-zero denominator guarded by abs_tol / reference_scale
        r_zero = compare_field_coverage(
            ["P1"],
            [{"id": "P1", "simulated": 1e-7, "field": 0.0}],
            abs_tol=1e-6,
        )
        self.assertEqual(r_zero["verdict"], Verdict.EVIDENCE_COMPLETE.value)

    def test_step_audit_and_non_ascii_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "part.step"
            dst = Path(tmp) / "part_clean.step"
            src.write_text(
                "ISO-10303-21;\n"
                "DATA;\n"
                "#1 = (LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.));\n"
                "#2 = MANIFOLD_SOLID_BREP('流体域',#3);\n"
                "ENDSEC;\n"
                "END-ISO-10303-21;\n",
                encoding="utf-8",
            )
            audit = audit_step_file(src)
            self.assertEqual(audit["length_unit"], "mm")
            self.assertEqual(audit["entities"]["MANIFOLD_SOLID_BREP"], 1)
            self.assertIn("PF-MESH-NONASCII-STEP", audit["pitfalls"])
            self.assertEqual(audit["verdict"], Verdict.FAIL.value)

            clean_step_non_ascii(src, dst)
            cleaned_audit = audit_step_file(dst)
            self.assertEqual(cleaned_audit["non_ascii_line_count"], 0)
            self.assertEqual(cleaned_audit["verdict"], Verdict.EVIDENCE_COMPLETE.value)

    def test_mesh_profile_and_h5_honest_fallback(self) -> None:
        res_ok = evaluate_mesh_quality(
            {"min_cell_volume": 1e-9, "min_orthogonal_quality": 0.25, "max_skewness": 0.75},
            profile="internal-steady-rans",
        )
        self.assertEqual(res_ok["overall_verdict"], Verdict.EVIDENCE_COMPLETE.value)

        res_neg = evaluate_mesh_quality(
            {"min_cell_volume": -1e-12, "min_orthogonal_quality": 0.25, "max_skewness": 0.75},
            profile="internal-steady-rans",
        )
        self.assertEqual(res_neg["overall_verdict"], Verdict.BLOCKED.value)

        with tempfile.TemporaryDirectory() as tmp:
            dummy_h5 = Path(tmp) / "mesh.cas.h5"
            dummy_h5.write_bytes(b"not-real-h5")
            # When h5py is absent, returns honest unavailable + coord_unit="unknown"
            try:
                import h5py  # noqa: F401
                has_h5py = True
            except ImportError:
                has_h5py = False

            if not has_h5py:
                out = audit_mesh_h5(dummy_h5)
                self.assertEqual(out["status"], "unavailable")
                self.assertEqual(out["coord_unit"], "unknown")
                self.assertIsNone(out["bbox_m"])

    def test_recovery_state_machine_bounds(self) -> None:
        sm = RecoveryStateMachine(RecoveryConfig(max_attempts=2, max_consecutive_worsening=1))

        # Rejects multi-variable change without halting
        d_multi = sm.evaluate(
            symptom="continuity_oscillation",
            current_residual=1e-2,
            proposed_changes={"urf_p": 0.2, "urf_u": 0.5},
        )
        self.assertEqual(d_multi.action, "reject_multi_variable_change")
        self.assertFalse(sm.halted)

        # Valid attempt 1
        d1 = sm.evaluate(
            symptom="continuity_oscillation",
            current_residual=1e-2,
            proposed_changes={"urf_p": 0.2},
        )
        self.assertEqual(d1.action, "apply_single_variable_recovery")
        self.assertEqual(d1.attempt_number, 1)

        # Residual worsening halts immediately
        d_worse = sm.evaluate(
            symptom="continuity_oscillation",
            current_residual=2e-2,
            proposed_changes={"urf_p": 0.15},
        )
        self.assertEqual(d_worse.action, "halt_residual_worsening")
        self.assertTrue(sm.halted)

        # Hard boundary halts immediately on fresh machine
        sm2 = RecoveryStateMachine()
        d_hb = sm2.evaluate(
            symptom="negative_cell_volume",
            current_residual=1e-3,
            proposed_changes={"urf_p": 0.2},
        )
        self.assertEqual(d_hb.action, "halt_hard_boundary")
        self.assertTrue(sm2.halted)

        # Negative residual also halts as hard boundary
        sm3 = RecoveryStateMachine()
        d_neg = sm3.evaluate(
            symptom="continuity_oscillation",
            current_residual=-1e-4,
            proposed_changes={"urf_p": 0.2},
        )
        self.assertEqual(d_neg.action, "halt_hard_boundary")
        self.assertEqual(d_neg.reason, "hard_boundary:negative_residual")

    def test_config_merge_dry_run_clear_reset_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            r1 = merge_update_config(
                config_path=cfg_path,
                updates={"ansys_root": "/opt/ansys/v242", "license_file": "secret-endpoint"},
            )
            self.assertEqual(r1["diff"]["license_file"]["after"], "<REDACTED_LICENSE>")

            # Dry run does not modify file
            r_dry = merge_update_config(
                config_path=cfg_path,
                updates={"pvpython": "/opt/paraview/pvpython"},
                dry_run=True,
            )
            self.assertTrue(r_dry["dry_run"])
            self.assertIsNone(load_config(cfg_path).pvpython)

            # Clear preserves other keys
            merge_update_config(config_path=cfg_path, clear_fields=["license-file"])
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.ansys_root, "/opt/ansys/v242")
            self.assertIsNone(loaded.license_file)

            # Reset clears all keys
            merge_update_config(config_path=cfg_path, reset=True)
            self.assertIsNone(load_config(cfg_path).ansys_root)


if __name__ == "__main__":
    unittest.main()
