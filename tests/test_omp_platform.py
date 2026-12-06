"""Unit tests for omp_platform modules (pitfalls, autopilot, physics_oracle, vision_critic, living_report)."""
from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform import autopilot, living_report, physics_oracle, pitfalls, surrogate, vision_critic


class PitfallsTests(unittest.TestCase):
    def test_registry_loads_and_renders_markdown(self) -> None:
        items = pitfalls.load_pitfalls()
        self.assertGreaterEqual(len(items), 8)
        md = pitfalls.render_markdown_table(items)
        self.assertIn("PF-FLUX-PM-BOUNDARIES", md)
        self.assertIn("| ID | Category |", md)

    def test_symptom_and_code_matching(self) -> None:
        hits = pitfalls.match_text("Error: eval: unbound variable pm/boundaries", mode="symptom", version="v242-sp0")
        self.assertEqual([h["id"] for h in hits], ["PF-FLUX-PM-BOUNDARIES"])
        code_hits = pitfalls.match_text("task.AddChildToTask()\nplt.quiver(x, y, u, v, angles='uv')", mode="code")
        ids = {h["id"] for h in code_hits}
        self.assertIn("PF-MESH-ADD-CHILD", ids)
        self.assertIn("PF-VIZ-INVERTED-QUIVER", ids)


class AutopilotTests(unittest.TestCase):
    def test_detects_pre_divergence_and_proposes_single_variable_urf(self) -> None:
        res = {"continuity": [1e-3 * (1.2 ** i) for i in range(15)]}
        dec = autopilot.evaluate_telemetry(res, current_urf={"pressure": 0.3})
        self.assertEqual(dec.state, "pre_divergence")
        self.assertTrue(dec.checkpoint_required)
        self.assertEqual(dec.single_variable_trial["parameter"], "urf.pressure")
        self.assertAlmostEqual(dec.single_variable_trial["proposed_after"], 0.2)

    def test_detects_limit_cycle_oscillation(self) -> None:
        res = {"continuity": [2e-2 if i % 2 == 0 else 1e-2 for i in range(20)]}
        dec = autopilot.evaluate_telemetry(res, current_urf={"pressure": 0.3})
        self.assertEqual(dec.state, "oscillating")
        self.assertTrue(dec.checkpoint_required)

    def test_rejects_false_convergence_when_monitor_drifts(self) -> None:
        res = {"continuity": [1e-5] * 20}
        mon = {"outlet_mass_flow": [100.0 + i * 0.5 for i in range(20)]}
        dec = autopilot.evaluate_telemetry(res, monitors=mon)
        self.assertEqual(dec.state, "monitor_drifting")

    def test_detects_nan_divergence_and_resource_pressure(self) -> None:
        dec_div = autopilot.evaluate_telemetry({"continuity": [1e-2, math.nan]})
        self.assertEqual(dec_div.state, "diverged")
        dec_mem = autopilot.evaluate_telemetry({"continuity": [1e-5] * 10}, commit_free_gb=1.2)
        self.assertEqual(dec_mem.state, "resource_pressure")
        self.assertTrue(dec_mem.checkpoint_required)


class PhysicsOracleTests(unittest.TestCase):
    def test_turbulent_laminar_mismatch_and_single_sided_continuity(self) -> None:
        out = physics_oracle.run_oracle(
            {
                "rho": 1.0,
                "velocity": 15.0,
                "diameter": 5.0,
                "mu": 1.8e-5,
                "turbulence_model": "laminar",
                "inflow_kg_s": 250.0,
                "outflow_kg_s": None,
            }
        )
        self.assertEqual(out["status"], "FAIL")
        by_name = {c["name"]: c["status"] for c in out["checks"]}
        self.assertEqual(by_name["reynolds_regime"], "FAIL")
        self.assertEqual(by_name["continuity"], "UNKNOWN")

    def test_consistent_turbulent_pipe_is_evidence_complete(self) -> None:
        re = 1.0 * 10.0 * 1.0 / 1.8e-5
        f_d = physics_oracle.haaland_friction_factor(re)
        dp = f_d * (20.0 / 1.0) * 0.5 * 1.0 * 100.0 * 2.0
        out = physics_oracle.run_oracle(
            {
                "rho": 1.0,
                "velocity": 10.0,
                "diameter": 1.0,
                "length": 20.0,
                "mu": 1.8e-5,
                "simulated_dp_pa": dp,
                "turbulence_model": "realizable-k-epsilon",
                "inflow_kg_s": 100.0,
                "outflow_kg_s": 99.98,
                "yplus_mean": 85.0,
                "yplus_max": 180.0,
                "wall_treatment": "standard_wall_fn",
            }
        )
        self.assertEqual(out["status"], "EVIDENCE-COMPLETE")


class VisionCriticTests(unittest.TestCase):
    def test_flags_redlines_and_emits_declarative_patches(self) -> None:
        recipe = {
            "journal_preset": "elsevier-2col",
            "suptitle": "Should not appear",
            "show_suptitle": True,
            "panels": [
                {
                    "invert_y": True,
                    "layers": [
                        {"kind": "contour", "cmap": "jet", "smooth": False},
                        {"kind": "vector", "angles": "uv"},
                    ],
                }
            ],
        }
        receipt = {"figures": [{"scene": "s1", "outline_loops": 3, "distribution": {"clipped_above_fraction": 0.12}}]}
        audit = {"non_white_fraction": 0.05, "text_overlaps": 2}
        res = vision_critic.critique_figure(recipe=recipe, render_receipt=receipt, audit_report=audit)
        self.assertEqual(res["verdict"], "revise")
        codes = {f["code"] for f in res["findings"]}
        self.assertTrue(
            {
                "journal.internal-suptitle",
                "colormap.banned",
                "contour.flat-facets",
                "vector.inverted-uv",
                "colorbar.excessive-clipping",
                "geometry.multiple-outline-loops",
                "layout.sparse-canvas",
                "layout.text-overlap",
            }.issubset(codes)
        )
        self.assertGreaterEqual(len(res["patch_ops"]), 4)


class LivingReportTests(unittest.TestCase):
    def test_renders_bindings_and_diffs_runs(self) -> None:
        tmpl = "Mass flow = {{derived/metrics.json:mass_flow_kg_s|:.2f}} kg/s, err = {{derived/metrics.json:err_pct|:.1f}}%"
        with tempfile.TemporaryDirectory() as td:
            ra = Path(td) / "run_a"
            rb = Path(td) / "run_b"
            (ra / "derived").mkdir(parents=True)
            (rb / "derived").mkdir(parents=True)
            (ra / "derived" / "metrics.json").write_text(json.dumps({"mass_flow_kg_s": 120.456, "err_pct": 2.4}), encoding="utf-8")
            (rb / "derived" / "metrics.json").write_text(json.dumps({"mass_flow_kg_s": 122.0, "err_pct": 1.2}), encoding="utf-8")

            rendered = living_report.render_living_template(tmpl, ra)
            self.assertEqual(rendered["status"], "EVIDENCE-COMPLETE")
            self.assertEqual(rendered["rendered_text"], "Mass flow = 120.46 kg/s, err = 2.4%")

            diff = living_report.diff_runs_for_template(tmpl, ra, rb)
            self.assertEqual(diff["status"], "EVIDENCE-COMPLETE")
            self.assertEqual(len(diff["rows"]), 2)

            bad = living_report.render_living_template("{{derived/metrics.json:missing_key}}", ra)
            self.assertEqual(bad["status"], "FAIL")


class SurrogateTests(unittest.TestCase):
    def test_fit_loocv_extrapolation_guard_and_min_abs_screening(self) -> None:
        # Synthetic sensor error surface: error = (h - 15)^2 + 0.01*(theta - 90)^2
        xs, ys = [], []
        for h in (5.0, 10.0, 15.0, 20.0, 25.0):
            for th in (0.0, 45.0, 90.0, 135.0, 180.0):
                xs.append([h, th])
                ys.append((h - 15.0) ** 2 + 0.005 * (th - 90.0) ** 2)
        model = surrogate.ScalarSurrogate(["height_m", "angle_deg"], "error_pct").fit(xs, ys)
        cv = model.loocv()
        self.assertGreater(cv.r2, 0.94)
        self.assertLess(cv.rmse, 10.0)

        with self.assertRaises(ValueError):
            model.predict([[30.0, 90.0]])  # outside [5, 25]

        report = model.screen_grid(points_per_dim=21, objective="min_abs", top_k=3)
        self.assertTrue(report["screening_only"])
        best = report["top_candidates"][0]
        self.assertAlmostEqual(best["height_m"], 15.0, delta=1.5)
        self.assertAlmostEqual(best["angle_deg"], 90.0, delta=10.0)
        self.assertLess(abs(best["predicted_error_pct"]), 0.5)


if __name__ == "__main__":
    unittest.main()
