from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parents[4] / "packages" / "omp-fluent-mcp" / "src"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks.diagnose_transcript import diagnose  # noqa: E402


class DiagnoseTranscriptTest(unittest.TestCase):
    def test_decodes_gbk_and_parses_sst_energy_residuals_and_signatures(self):
        content = (
            "正在初始化流场...\n"
            "  iter  continuity  x-velocity  y-velocity      energy           k       omega     time/iter\n"
            "     1  1.0000e+00  3.2000e-02  2.1000e-02  5.0000e-04  1.2000e-01  4.1000e-01  0:00:05   99\n"
            "     2  4.5000e-01  1.4000e-02  9.1000e-03  2.1000e-04  6.5000e-02  1.8000e-01  0:00:04   98\n"
            "reversed flow in 24 faces on pressure-outlet outlet_main.\n"
            "turbulent viscosity limited to viscosity ratio of 1.000000e+05 in 17 cells\n"
            "Divergence detected in AMG solver: pressure correction\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            trn = Path(directory) / "sample.trn"
            trn.write_bytes(content.encode("gbk"))
            summary, fields, rows = diagnose(trn)

        self.assertEqual(summary["encoding_used"], "gbk")
        self.assertEqual(fields, ["continuity", "x-velocity", "y-velocity", "energy", "k", "omega"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(summary["last_iteration"], 2)
        self.assertAlmostEqual(summary["final"]["omega"], 0.18)
        codes = {s["code"] for s in summary["signatures"]}
        self.assertEqual(codes, {"reversed_flow", "turbulence_clipping", "divergence_amg"})
        self.assertIn("references/recovery.md#divergence-or-non-finite-field", summary["suggested_recovery_rows"])

    def test_detects_stall_and_unbound_pm_boundaries(self):
        lines = ["  iter  continuity  x-velocity  y-velocity  time/iter"]
        for idx in range(1, 31):
            lines.append(f"  {idx:4d}  5.0000e-02  1.0000e-03  1.0000e-03  0:00:01  {30 - idx}")
        lines.append("Error: eval: unbound variable\nError Object: pm/boundaries")
        with tempfile.TemporaryDirectory() as directory:
            trn = Path(directory) / "stall.trn"
            trn.write_text("\n".join(lines), encoding="utf-8")
            summary, _, _ = diagnose(trn)

        self.assertTrue(summary["stall_detected"])
        self.assertIn("continuity", summary["stalled_fields"])
        codes = {s["code"] for s in summary["signatures"]}
        self.assertIn("unbound_pm_boundaries", codes)

    def test_recovery_refs_name_real_headings(self):
        root = SKILL_ROOT
        sample = (
            "Divergence detected in AMG solver: pressure\n"
            "negative cell volume\n"
            "reversed flow in 3 faces on outlet\n"
            "turbulent viscosity limited to viscosity ratio of 1e5 in 4 cells\n"
            "Error: eval: unbound variable pm/boundaries\n"
            "ANSYS license manager error\n"
            'Error: Failed to update task "Create Local Refinement Regions" missing Labels\n'
            "Stair-stepping of all boundary layers occurred at 2 locations \n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.trn"
            path.write_text(sample, encoding="utf-8")
            summary, _, _ = diagnose(path)
        for ref in summary["suggested_recovery_rows"]:
            file_part, _, fragment = ref.partition("#")
            text = (root / file_part).read_text(encoding="utf-8")
            if not fragment:
                self.assertTrue((root / file_part).is_file(), ref)
                continue
            slugs = [
                line.lstrip("#").strip().lower().replace(" ", "-")
                for line in text.splitlines()
                if line.startswith("#")
            ]
            self.assertIn(fragment, slugs, ref)


    def test_local_daemon_placeholder_is_license_checkout_failed(self):
        sample = (
            "Connected License Server List:\t<Shared_Web_License_Server>\n"
            "Unexpected license problem; exiting.\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "placeholder.trn"
            path.write_text(sample, encoding="utf-8")
            summary, _, _ = diagnose(path)
        hits = [s for s in summary["signatures"] if s["code"] == "license_checkout_failed"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["recovery_ref"], "references/license-recovery.md")
        self.assertGreaterEqual(hits[0]["count"], 2)
    def test_parses_meshing_boi_labels_task_fail_and_stair_stepping(self):
        boi_sample = (
            'Error: Failed to update task "Create Local Refinement Regions" '
            'as value(s) for below argument(s) are not provided: Labels\n'
            "Stair-stepping of all boundary layers occurred at 2 locations \n"
        )
        task_sample = 'Error: Failed to update task "Generate the Volume Mesh"\n'
        with tempfile.TemporaryDirectory() as directory:
            p1 = Path(directory) / "boi.log"
            p1.write_text(boi_sample, encoding="utf-8")
            s1, _, _ = diagnose(p1)
            p2 = Path(directory) / "vol.log"
            p2.write_text(task_sample, encoding="utf-8")
            s2, _, _ = diagnose(p2)
        self.assertEqual({s["code"] for s in s1["signatures"]}, {"meshing_boi_missing_labels", "boundary_layer_stair_stepping"})
        self.assertEqual([s["code"] for s in s2["signatures"]], ["meshing_task_failed"])

if __name__ == "__main__":
    unittest.main()
