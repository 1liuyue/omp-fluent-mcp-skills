"""End-to-end regression tests for all 11 L0-L4 SOP engineering capabilities
and all Standards/Spec code-review defect fixes.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from omp_platform.autopilot import evaluate_transcript_and_plan
from omp_platform.field_validation import validate_field_vs_cfd
from omp_platform.gci_sensitivity import compute_gci, rank_sensitivity
from omp_platform.monitor_audit import audit_monitor_file
from omp_platform.operating_point import convert_and_crosscheck
from omp_platform.physics_oracle import run_oracle
from omp_platform.pitfalls import match_text
from omp_platform.preflight import probe_resources
from omp_platform.step_audit import audit_step_file, clean_step_ascii
from omp_platform.vision_critic import critique_figure
from omp_platform.yplus_audit import audit_yplus_arrays

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECKS_DIR = REPO_ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks"


class TestSop11Items(unittest.TestCase):
    def test_01_l0_provenance_gate_blocks_unverified_class_c_high(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "run_prov"
            subprocess.check_call(
                [sys.executable, str(CHECKS_DIR / "init_run.py"), "--run-dir", str(d), "--mode", "audit", "--decision", "prov test"],
                stdout=subprocess.DEVNULL,
            )
            r = json.loads((d / ".evidence" / "run.json").read_text(encoding="utf-8"))
            r["input_provenance"] = [
                {
                    "parameter": "wall_roughness",
                    "tier": "C",
                    "source": "assumed",
                    "sensitivity": "high",
                    "dimensionless_proof": "ks+ < 5 smooth wall check",
                    "sensitivity_evidence": None,
                }
            ]
            (d / ".evidence" / "run.json").write_text(json.dumps(r), encoding="utf-8")
            g = json.loads((d / ".evidence" / "gates.json").read_text(encoding="utf-8"))
            for entry in g["gates"]:
                if entry["name"] == "delivery":
                    entry.update({"verdict": "PASS", "approver": "eng", "approval_method": "human-visual"})
            (d / ".evidence" / "gates.json").write_text(json.dumps(g), encoding="utf-8")
            p1 = subprocess.run([sys.executable, str(CHECKS_DIR / "validate_run.py"), str(d)], capture_output=True, text=True)
            self.assertIn("provenance.c-high-unverified", p1.stdout)

    def test_02_l0_operating_point_conversion_and_conflict(self) -> None:
        r1 = convert_and_crosscheck(temp_c=50.0, diameter_m=2.8, q_normal_nm3_h=350000.0, h2o_vol_frac=0.1, dry_basis_input=True)
        self.assertEqual(r1.status, "CONSISTENT")
        self.assertGreater(r1.reynolds, 1e6)
        r2 = convert_and_crosscheck(temp_c=50.0, diameter_m=2.8, q_actual_m3_h=r1.q_actual_m3_h, bulk_velocity_m_s=r1.bulk_velocity_m_s * 1.3)
        self.assertEqual(r2.status, "CONFLICT")
        with self.assertRaises(ValueError):
            convert_and_crosscheck(temp_c=50.0, diameter_m=2.8, q_actual_m3_h=float("nan"))

    def test_03_l1_step_audit_ascii_clean_no_underscores_and_brep_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dirty = Path(tmp) / "dirty.step"
            clean = Path(tmp) / "clean.step"
            dirty.write_text(
                "ISO-10303-21;\nHEADER;\nFILE_NAME('烟囱流道.step','',(''),(''),'','','');\nFILE_SCHEMA(('AP214'));\nENDSEC;\n"
                "DATA;\n#1=SI_UNIT(.MILLI.,.METRE.);\n#2=CLOSED_SHELL('外壳',());\n#3=MANIFOLD_SOLID_BREP('流体域',#2);\nENDSEC;\nEND-ISO-10303-21;\n",
                encoding="utf-8",
            )
            r_dirty = audit_step_file(dirty)
            self.assertEqual(r_dirty.non_ascii_line_count, 3)
            res = clean_step_ascii(dirty, clean)
            self.assertEqual(res["output_non_ascii_line_count"], 0)
            self.assertEqual(res["output_verdict"], "EVIDENCE-COMPLETE")
            self.assertTrue(res["brep_manifest"]["topology_match"])
            self.assertNotIn("____", clean.read_text(encoding="ascii"))

    def test_04_l2_oracle_and_pitfalls(self) -> None:
        oracle = run_oracle({"rho": 1.09, "velocity": 20.75, "diameter": 2.8, "mu": 1.96e-5, "turbulence_model": "standard-k-epsilon"})
        self.assertEqual(oracle["status"], "EVIDENCE-COMPLETE")
        hits = match_text("pm/boundaries", mode="symptom")
        self.assertTrue(any(h["id"] == "PF-FLUX-PM-BOUNDARIES" for h in hits))

    def test_05_l2_preflight_resources_and_canonical_abort_metrics(self) -> None:
        ok = probe_resources(target_dir=REPO_ROOT, cell_count=100_000, cores=2)
        self.assertIn(ok.verdict, {"EVIDENCE-COMPLETE", "WARN", "UNKNOWN"})
        self.assertNotEqual(ok.verdict, "PASS")
        for item in ok.recommended_abort_limits:
            self.assertIn(item["metric"], {"memory", "commit", "disk"})
        oom = probe_resources(target_dir=REPO_ROOT, cell_count=500_000_000, cores=4)
        self.assertEqual(oom.verdict, "FAIL")

    def test_06_l3_autopilot_catches_nan_transcript_divergence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trn = Path(tmp) / "div.trn"
            trn.write_text(
                "  iter  continuity  x-velocity  time/iter\n"
                "  1  1.0e-2  5.0e-3  0:00:01  10\n"
                "  2  1.#QNAN  nan  0:00:01  9\n",
                encoding="gbk",
            )
            plan = evaluate_transcript_and_plan(transcript_path=trn, probe_host_commit=False)
            self.assertEqual(plan["decision"]["state"], "diverged")

    def test_07_l3_monitor_out_non_finite_and_short_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "nan.out"
            p.write_text('("Iteration" "dp")\n1 100.0\n2 1.#QNAN\n3 105.0\n', encoding="utf-8")
            r = audit_monitor_file(p, window=10, max_drift_rel=0.01)
            self.assertEqual(r["status"], "FAIL")
            self.assertIsNone(r["max_observed_rel_drift"])
            json.dumps(r, allow_nan=False)
            p_short = Path(tmp) / "short.out"
            p_short.write_text('("Iteration" "dp")\n1 100.0\n2 100.1\n3 100.2\n', encoding="utf-8")
            rs = audit_monitor_file(p_short, window=10, max_drift_rel=0.01)
            self.assertEqual(rs["status"], "UNKNOWN")
            self.assertIsNone(rs["max_observed_rel_drift"])
            self.assertIsNone(rs["monitors"][0]["rel_drift"])

    def test_08_l4a_field_validation_flags_and_downgrades_out_of_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = Path(tmp) / "m.csv"
            c = Path(tmp) / "c.csv"
            m.write_text("x,v\n-0.1,9.0\n0.5,12.0\n1.2,9.0\n", encoding="utf-8")
            c.write_text("x,v\n0.0,8.8\n0.5,12.1\n1.0,8.9\n", encoding="utf-8")
            r = validate_field_vs_cfd(measured_csv=m, cfd_csv=c, measured_col="v", coord_col="x", max_mape_pct=10.0)
            self.assertEqual(len(r["out_of_bounds_points"]), 2)
            self.assertEqual(r["status"], "WARN")
            self.assertTrue(r["warnings"])

    def test_09_l4a_yplus_area_distribution_reports_max_location(self) -> None:
        r = audit_yplus_arrays(
            [20.0, 80.0, 145.0],
            face_areas=[0.05, 0.50, 0.45],
            coordinates=[[0.0, 0.0, 1.0], [1.0, 0.0, 2.0], [2.0, 1.0, 3.0]],
            wall_treatment="standard-wall-fn",
        )
        self.assertEqual(r["status"], "EVIDENCE-COMPLETE")
        self.assertEqual(r["max_location"]["face_index"], 2)
        self.assertEqual(r["max_location"]["coords"], [2.0, 1.0, 3.0])

    def test_10_l4a_gci_celik_2008_nonuniform_and_divergence(self) -> None:
        g = compute_gci(n_fine=18000, n_medium=8000, n_coarse=4500, phi_fine=6.063, phi_medium=5.972, phi_coarse=5.863, dim=2)
        self.assertAlmostEqual(g["apparent_order_p"], 1.534, places=2)
        self.assertAlmostEqual(g["gci_fine_21_pct"], 2.175, places=1)
        # Non-uniform exact 1st-order convergence: r21=2.0, r32=1.3 -> |e21|=1.0 > |e32|=0.6 yet converging!
        g_nu = compute_gci(n_fine=67600, n_medium=16900, n_coarse=10000, phi_fine=101.0, phi_medium=102.0, phi_coarse=102.6, dim=2)
        self.assertEqual(g_nu["status"], "EVIDENCE-COMPLETE")
        self.assertAlmostEqual(g_nu["apparent_order_p"], 1.0, places=2)
        # Non-asymptotic jump (e32 == 0, e21 != 0) must FAIL
        g_jump = compute_gci(n_fine=18000, n_medium=8000, n_coarse=4500, phi_fine=10.0, phi_medium=8.0, phi_coarse=8.0, dim=2)
        self.assertEqual(g_jump["status"], "FAIL")
        self.assertEqual(g_jump["convergence_type"], "non_asymptotic_jump")
        # Monotonic divergence must FAIL
        g_div = compute_gci(n_fine=18000, n_medium=8000, n_coarse=4500, phi_fine=10.0, phi_medium=5.0, phi_coarse=3.0, dim=2)
        self.assertEqual(g_div["status"], "FAIL")
        self.assertEqual(g_div["convergence_type"], "monotonic_divergence")
        self.assertIsNone(g_div["gci_fine_21_pct"])
        with self.assertRaises(ValueError):
            rank_sensitivity(baseline_value=100.0, perturbations=[{"parameter": "x", "tier": "C", "perturbed_value": float("nan")}])
        s = rank_sensitivity(baseline_value=100.0, perturbations=[{"parameter": "roughness", "tier": "C", "low_value": 90.0, "high_value": 110.0}], flip_threshold_pct=5.0)
        self.assertEqual(s["dominant_class_c_parameters"], ["roughness"])

    def test_11_l4b_vision_critic_catches_blank_and_low_dpi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blank = Path(tmp) / "blank.png"
            Image.new("RGB", (1000, 600), (255, 255, 255)).save(blank, dpi=(72, 72))
            r = critique_figure(image_path=blank, min_dpi=150.0)
            self.assertEqual(r["verdict"], "revise")
            codes = {f["code"] for f in r["findings"]}
            self.assertIn("image.blank-frame", codes)
            self.assertIn("image.low-dpi", codes)


if __name__ == "__main__":
    unittest.main()
