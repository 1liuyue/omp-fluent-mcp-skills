from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import post_calc  # noqa: E402


class PostCalcTest(unittest.TestCase):
    def test_weighted_mean_integral_time_avg_equiv_diameter_and_fft(self):
        wm = post_calc.calc_weighted_mean([1.0, 3.0], [1.0, 3.0], region="wall", units="K")
        self.assertAlmostEqual(wm["outputs"]["value"], 2.5)
        self.assertEqual(wm["calculation"], "weighted-mean")
        self.assertIn("formula", wm)

        wi = post_calc.calc_weighted_integral([2.0, 4.0], [1.5, 2.5], region="fluid", units="W/m^3", weight_kind="volume", result_units="W")
        self.assertAlmostEqual(wi["outputs"]["value"], 13.0)
        self.assertEqual(wi["units"], "W")

        ta = post_calc.calc_time_average([0.0, 1.0, 2.0], [0.0, 2.0, 0.0], region="outlet", units="m/s")
        self.assertAlmostEqual(ta["outputs"]["value"], 1.0)

        ed2 = post_calc.calc_equiv_diameter(math.pi, dimension=2, region="bubble", measure_unit="m^2")
        self.assertAlmostEqual(ed2["outputs"]["value"], 2.0)
        ed3 = post_calc.calc_equiv_diameter(math.pi / 6.0, dimension=3, region="bubble", measure_unit="m³")
        self.assertAlmostEqual(ed3["outputs"]["value"], 1.0)

        ts = [i * 0.01 for i in range(100)]
        vals = [5.0 + 2.0 * math.cos(2.0 * math.pi * 10.0 * t) for t in ts]
        fft = post_calc.calc_fft_spectrum(ts, vals, region="probe", units="Pa")
        peak = fft["outputs"]["dominant_peaks"][0]
        self.assertAlmostEqual(peak["frequency_hz"], 10.0, places=4)
        self.assertAlmostEqual(peak["amplitude"], 2.0, places=3)

    def test_invalid_inputs_and_unit_mismatches_rejected(self):
        with self.assertRaises(ValueError):
            post_calc.calc_weighted_mean([1.0, 2.0], [-1.0, 2.0], region="r", units="Pa")
        with self.assertRaises(ValueError):
            post_calc.calc_time_average([0.0, 1.0, 1.0], [1.0, 2.0, 3.0], region="r", units="K")
        with self.assertRaises(ValueError):
            post_calc.calc_equiv_diameter(1.0, dimension=3, region="b", measure_unit="m^2")
        with self.assertRaises(ValueError):
            post_calc.calc_fft_spectrum([0.0, 0.1, 0.3, 0.4], [1.0, 2.0, 3.0, 4.0], region="p", units="Pa")

    def test_cli_csv_and_out_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            csv_path = root / "samples.csv"
            csv_path.write_text("val,area\n10,1\n20,3\n", encoding="utf-8")
            out_json = root / "derived" / "wm.json"
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "post_calc.py"),
                 "weighted-mean", "--csv", str(csv_path), "--val-col", "val", "--weight-col", "area",
                 "--region", "inlet", "--units", "m/s", "--out", str(out_json)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            loaded = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertAlmostEqual(loaded["outputs"]["value"], 17.5)
            self.assertEqual(loaded["region"], "inlet")


if __name__ == "__main__":
    unittest.main()
