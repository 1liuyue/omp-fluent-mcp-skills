"""P6 tests for 7 single types, 9 composite templates, ParaView script gen, deterministic figure QC, and offline demos."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

from omp_platform.verdicts import Verdict
from omp_platform.viz import (
    COMPOSITE_TEMPLATES,
    FIGURE_PRESETS,
    SINGLE_FIGURE_TYPES,
    audit_figure_manifest,
    build_paraview_batch_script,
    check_image_content,
    check_shared_colorbar_consistency,
    check_text_bbox_collisions,
    render_figure_contract,
)

ROOT = Path(__file__).resolve().parents[1]


class TestP6VizAndDemos(unittest.TestCase):
    def test_templates_and_paraview_batch_script(self) -> None:
        self.assertEqual(len(SINGLE_FIGURE_TYPES), 7)
        self.assertEqual(len(COMPOSITE_TEMPLATES), 9)
        self.assertIn("geometry_locator_sections", COMPOSITE_TEMPLATES)
        self.assertIn("thesis-cn", FIGURE_PRESETS)

        script = build_paraview_batch_script(
            case_path="final.cas.h5",
            output_png="velocity.png",
            field_name="velocity-magnitude",
            scalar_range=(0.0, 25.0),
        )
        self.assertIn("paraview.simple", script)
        self.assertIn("RescaleTransferFunction(0.0, 25.0)", script)
        self.assertIn("SaveScreenshot", script)

    def test_deterministic_figure_qc_catches_white_roi_collision_and_colorbar_clip(self) -> None:
        # Pure white image MUST fail (fixes legacy getbbox() bug)
        white = np.full((64, 64, 3), 255, dtype=np.uint8)
        res_white = check_image_content(white)
        self.assertEqual(res_white["verdict"], Verdict.FAIL.value)
        self.assertTrue(res_white["all_white"])

        # Border has axes/title (non-uniform full image), but ROI plot interior is pure white -> MUST fail!
        bordered = np.full((100, 100, 3), 255, dtype=np.uint8)
        bordered[0:10, :, :] = 0  # black title bar
        res_full = check_image_content(bordered)
        self.assertEqual(res_full["verdict"], Verdict.EVIDENCE_COMPLETE.value)
        res_roi = check_image_content(bordered, roi_box=(20, 20, 80, 80))
        self.assertEqual(res_roi["verdict"], Verdict.FAIL.value)
        self.assertTrue(res_roi["all_white"])

        # Uniform field explicitly expected -> allowed
        res_uniform_ok = check_image_content(white, uniform_field_expected=True)
        self.assertEqual(res_uniform_ok["verdict"], Verdict.EVIDENCE_COMPLETE.value)

        # Text bbox collision & canvas clipping
        col = check_text_bbox_collisions(
            [
                {"label": "a", "x0": 0, "y0": 0, "x1": 20, "y1": 20},
                {"label": "b", "x0": 15, "y0": 10, "x1": 35, "y1": 30},
            ],
            canvas_size=(30, 30),
        )
        self.assertEqual(col["verdict"], Verdict.FAIL.value)
        self.assertEqual(col["collision_count"], 1)
        self.assertEqual(col["clipped_count"], 1)

        # Shared colorbar clipping panel max
        cb_bad = check_shared_colorbar_consistency([(0.0, 10.0), (1.0, 25.0)], (0.0, 10.0))
        self.assertEqual(cb_bad["verdict"], Verdict.FAIL.value)
        self.assertTrue(cb_bad["over_clipped"])

        cb_ok = check_shared_colorbar_consistency([(0.0, 10.0), (1.0, 25.0)], (0.0, 25.0))
        self.assertEqual(cb_ok["verdict"], Verdict.EVIDENCE_COMPLETE.value)

        # NaN in colorbar or panel range MUST fail
        cb_nan = check_shared_colorbar_consistency([(0.0, 10.0)], (0.0, float("nan")))
        self.assertEqual(cb_nan["verdict"], Verdict.FAIL.value)

    def test_render_contract_and_manifest_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "viz-run"
            out = render_figure_contract(
                run_dir,
                figure_id="fig_sections",
                template="geometry_locator_sections",
                backend="paraview",
                panel_data=[[0.0, 5.0], [2.0, 12.0]],
                pvpython=None,
            )
            self.assertEqual(out["entry"]["shared_colorbar_range"], [0.0, 12.0])
            mpath = Path(out["manifest_path"])
            self.assertEqual(audit_figure_manifest(mpath)["verdict"], Verdict.EVIDENCE_COMPLETE.value)

            # Tamper recipe -> manifest audit detects SHA-256 mismatch
            Path(out["recipe_path"]).write_text('{"tampered": true}\n', encoding="utf-8")
            self.assertEqual(audit_figure_manifest(mpath)["verdict"], Verdict.FAIL.value)

            # Invalid figure_id with path traversal rejected
            with self.assertRaises(ValueError):
                render_figure_contract(run_dir, figure_id="../escape", template="contour_2d")

            # Corrupt manifest JSON returns FAIL cleanly
            mpath.write_text("{corrupt", encoding="utf-8")
            self.assertEqual(audit_figure_manifest(mpath)["verdict"], Verdict.FAIL.value)

    @unittest.skipIf(os.environ.get("OMP_SKIP_DEMO_SUBTEST") == "1", "Executed as a dedicated Suite A gate")
    def test_pyfluent_6_case_offline_demo_suite_executes_cleanly(self) -> None:
        proc = subprocess.run(
            [sys.executable, "demo/run_pyfluent_demos.py", "--offline"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        summary_info = json.loads(proc.stdout)
        self.assertEqual(summary_info["status"], "ok")
        self.assertEqual(summary_info["case_count"], 9)
        summary_path = Path(summary_info["summary_path"])
        self.assertTrue(summary_path.is_file())
        data = json.loads(summary_path.read_text(encoding="utf-8"))
        for case in data.values():
            for plan in case.get("plans", {}).values():
                self.assertEqual(plan["physical_projection_version"], 2)
                for key in ("physical_sha256", "binding_sha256"):
                    self.assertRegex(plan[key], r"^[0-9a-f]{64}$")
        self.assertIn("build_mesh", data["07-ahmed-body"]["plans"]["mesh_spec.json"]["compiled_op_types"])
        self.assertIn("spec_dbns_sa_fmg.json", data["08-external-compressible-flow"]["plans"])
        wing = data["08-external-compressible-flow"]["plans"]
        folder = ROOT / "demo/aero-compressible-transient/08-external-compressible-flow"
        for archive in ("live_3d.json", "live_12l.json"):
            evidence = json.loads((folder / archive).read_bytes())
            for phase, op in (("mesh", "build_mesh"), ("initial", "load_case"), ("resume", "load_case_data")):
                plan = wing[evidence[phase]["spec_file"]]
                # The source hash pins the full Windows project, including the mesh and concrete bindings.
                source = (folder / evidence[phase]["spec_file"]).read_text(encoding="utf-8")
                frozen = source.replace("\n", "\r\n").encode("utf-8")
                self.assertEqual(hashlib.sha256(frozen).hexdigest(), evidence[phase]["spec_sha256"])
                self.assertEqual(plan["compiled_op_types"][0], op)
            resume = json.loads((folder / evidence["resume"]["spec_file"]).read_bytes())
            self.assertEqual(resume["source"]["sha256"], evidence["initial"]["case_sha256"])
            self.assertEqual(resume["source"]["data_sha256"], evidence["initial"]["data_sha256"])
            self.assertFalse(evidence["resume"]["port_check"]["pressure_farfield"]["matches"])
            proof = evidence["resume"]["farfield_roundoff"]
            self.assertLessEqual(proof["delta_kg_s"], proof["gross_ulp_kg_s"])
        stages = data["09-transient-compressible-nozzle"]["plans"]["spec.json"]["stages"]
        self.assertEqual(len(stages), 2)
        self.assertEqual(stages[1]["steps"], 100)
        self.assertEqual(data["01-mixing-elbow"]["route"], "solve")
        self.assertEqual(data["01-mixing-elbow"]["figure_qc"]["all_white_check"]["verdict"], Verdict.FAIL.value)
        self.assertEqual(data["01-mixing-elbow"]["figure_qc"]["colorbar_clip_check"]["verdict"], Verdict.FAIL.value)
        self.assertEqual(data["02-conjugate-heat-transfer"]["route"], "regional_solve")
        self.assertEqual(data["02-conjugate-heat-transfer"]["l2_mesh_route"], "regional_setup")
        self.assertEqual(data["03-parametric-static-mixer"]["explicit_dp_count"], 3)
        self.assertEqual(data["04-species-transport"]["reactions"], "eddy-dissipation")
        self.assertEqual(data["05-catalytic-converter"]["route"], "regional_solve")
        self.assertEqual(data["05-catalytic-converter"]["l2_mesh_route"], "regional_setup")
        self.assertEqual(data["06-exhaust-system-ftm"]["route"], "mesh_then_solve")
        self.assertEqual(data["06-exhaust-system-ftm"]["step_audit"]["cleaned_verdict"], Verdict.EVIDENCE_COMPLETE.value)
        self.assertEqual(
            data["06-exhaust-system-ftm"]["mesh_quality_negative_volume"]["overall_verdict"],
            Verdict.BLOCKED.value,
        )


if __name__ == "__main__":
    unittest.main()
