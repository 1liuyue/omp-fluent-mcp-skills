import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "demo" / "examples" / "stack_small_1to50.json"


class DemoStackSmallContractTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(CONFIG.read_text(encoding="utf-8"))

    def test_inputs_and_models_exist_under_demo_subfolders(self):
        for key in ("source_step", "test_md", "model_step", "model_fcstd"):
            path = ROOT / self.cfg[key]
            self.assertTrue(path.is_file(), f"missing {key}: {path}")
        self.assertEqual(self.cfg["similarity_mode"], "geometric-only")
        self.assertFalse(Path(self.cfg["source_step"]).resolve() == Path(self.cfg["model_step"]).resolve())

    def test_similarity_modes_and_reynolds_are_explicit(self):
        fluid = self.cfg["fluid"]
        inlet = self.cfg["inlet"]
        scale = float(self.cfg["scale"])
        dh_model = float(inlet["hydraulic_diameter_m"])
        dh_proto = dh_model / scale
        v_proto = float(inlet["velocity_m_s"])
        rho = float(fluid["rho_kg_m3"])
        mu = float(fluid["mu_pa_s"])
        re_proto = rho * v_proto * dh_proto / mu
        re_geometric = rho * v_proto * dh_model / mu
        re_matched = rho * (v_proto * dh_proto / dh_model) * dh_model / mu
        self.assertGreater(re_proto, 1e6)
        self.assertAlmostEqual(re_proto / re_geometric, 1.0 / scale, places=6)
        self.assertAlmostEqual(re_matched, re_proto, places=3)
        self.assertTrue(any("geometric 1:50" in item.lower() or "几何 1:50" in item for item in self.cfg["limitations"]))

    def test_demo_scripts_are_tracked_and_not_machine_bound(self):
        scripts = ROOT / "demo" / "scripts"
        for name in (
            "stack_small_model.py", "stack_small_cfd.py", "freecad_mcp.py",
            "export_results.py", "README.md",
        ):
            self.assertTrue((scripts / name).is_file(), name)
        for name in ("stack_small_model.py", "stack_small_cfd.py", "freecad_mcp.py", "export_results.py", "README.md"):
            text = (scripts / name).read_text(encoding="utf-8")
            self.assertNotIn("E:/case", text)
            self.assertNotIn("E:\\\\case", text)
            self.assertNotIn("E:\\case", text)
            self.assertNotIn("D:/software/FreeCAD", text)
            self.assertNotIn("D:\\software\\FreeCAD", text)
        for doc in (ROOT / "demo" / "README.md", ROOT / "docs" / "tools" / "freecad-mcp.md"):
            text = doc.read_text(encoding="utf-8")
            self.assertNotIn("D:\\software\\FreeCAD", text)
            self.assertNotIn("D:/software/FreeCAD", text)
        cfd_text = (scripts / "stack_small_cfd.py").read_text(encoding="utf-8")
        self.assertNotIn('cmap="turbo"', cfd_text)

    def test_committed_snapshots_have_no_machine_paths(self):
        for name in ("stack_small_summary.json", "stack_small_run_config.json"):
            text = (ROOT / "demo" / "results" / name).read_text(encoding="utf-8")
            self.assertNotIn("E:/case", text)
            self.assertNotIn("E:\\\\case", text)
        # The task note links its geometry by relative path, not a file:/// URL.
        task = (ROOT / "demo" / "inputs" / "test.md").read_text(encoding="utf-8")
        self.assertNotIn("file:///E:", task)
        self.assertIn("(stack_fluid_domain.STEP)", task)


if __name__ == "__main__":
    unittest.main()
