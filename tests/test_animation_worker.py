from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "render" / "fluent_viz_worker.py"


def _write_quad_npz(path: Path, values: list[float]) -> None:
    pts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0]], dtype=float)
    conn = np.array([4, 0, 1, 2, 3], dtype=int)
    np.savez(path, vertices=pts, connectivity=conn, values=np.asarray(values, dtype=float))


class AnimationWorkerTest(unittest.TestCase):
    def test_transient_frozen_range_and_camera_orbit_and_invalid_rejections(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            f0 = root / "f0.npz"
            f1 = root / "f1.npz"
            _write_quad_npz(f0, [1.0, 2.0, 3.0, 4.0])
            _write_quad_npz(f1, [2.0, 4.0, 6.0, 10.0])

            # 1. Transient animation freezes global color range [1.0, 10.0]
            spec_tr = root / "transient.json"
            spec_tr.write_text(json.dumps({
                "animation_kind": "transient",
                "name": "vel_anim",
                "duration_ms": 150,
                "scene": {"kind": "contour", "field": "velocity", "surfaces": ["plane"], "size": [320, 240], "view": "xy"},
                "frames": [
                    {"time_s": 0.1, "npz": str(f0)},
                    {"time_s": 0.2, "npz": str(f1)},
                ],
            }), encoding="utf-8")
            out_tr = root / "out_tr"
            proc = subprocess.run(
                [sys.executable, str(WORKER), "animate", "--spec", str(spec_tr), "--out", str(out_tr)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            receipt = json.loads((out_tr / "animation-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["animation_kind"], "transient")
            self.assertEqual(receipt["range_source"], "frozen-global")
            self.assertEqual(receipt["shading_mode"], "smooth-nodal (area-weighted cell-to-point)")
            self.assertEqual(receipt["color_range"], [1.0, 10.0])
            self.assertEqual(receipt["frame_count"], 2)
            self.assertTrue((out_tr / "vel_anim.gif").is_file())
            self.assertGreater((out_tr / "vel_anim.gif").stat().st_size, 100)
            from PIL import Image

            with Image.open(out_tr / "vel_anim.gif") as gif_img:
                self.assertEqual(gif_img.mode, "P")
                self.assertEqual(getattr(gif_img, "n_frames", 1), 2)

            # Verify smooth=False yields flat-cell shading_mode
            spec_flat = root / "flat.json"
            spec_flat.write_text(json.dumps({
                "animation_kind": "parameter-sweep",
                "name": "flat_anim",
                "scene": {"kind": "contour", "field": "velocity", "surfaces": ["plane"], "size": [160, 120], "smooth": False},
                "frames": [{"label": "f0", "npz": str(f0)}, {"label": "f1", "npz": str(f1)}],
            }), encoding="utf-8")
            p_flat = subprocess.run(
                [sys.executable, str(WORKER), "animate", "--spec", str(spec_flat), "--out", str(root / "out_flat")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_flat.returncode, 0, p_flat.stderr + p_flat.stdout)
            flat_receipt = json.loads((root / "out_flat" / "animation-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(flat_receipt["shading_mode"], "flat-cell")

            # 2. Camera-orbit produces steady-orbit labels
            spec_orb = root / "orbit.json"
            spec_orb.write_text(json.dumps({
                "animation_kind": "camera-orbit",
                "name": "orbit_anim",
                "azimuth_steps": 3,
                "scene": {"kind": "contour", "field": "velocity", "surfaces": ["plane"], "size": [320, 240]},
                "frame": {"npz": str(f0)},
            }), encoding="utf-8")
            out_orb = root / "out_orb"
            proc_orb = subprocess.run(
                [sys.executable, str(WORKER), "animate", "--spec", str(spec_orb), "--out", str(out_orb)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_orb.returncode, 0, proc_orb.stderr + proc_orb.stdout)
            orb_receipt = json.loads((out_orb / "animation-receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(orb_receipt["animation_kind"], "camera-orbit")
            self.assertEqual(orb_receipt["frame_count"], 3)
            self.assertIn("steady view orbit", orb_receipt["frames"][0]["label"])

            # 3. Reject non-monotonic time_s and <2 frames
            bad_time = root / "bad_time.json"
            bad_time.write_text(json.dumps({
                "animation_kind": "transient",
                "name": "bad",
                "scene": {"kind": "contour", "field": "velocity", "surfaces": ["plane"]},
                "frames": [{"time_s": 0.2, "npz": str(f0)}, {"time_s": 0.1, "npz": str(f1)}],
            }), encoding="utf-8")
            p_bad = subprocess.run(
                [sys.executable, str(WORKER), "animate", "--spec", str(bad_time), "--out", str(root / "out_bad")],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_bad.returncode, 0)

            too_few = root / "too_few.json"
            too_few.write_text(json.dumps({
                "animation_kind": "transient",
                "name": "few",
                "scene": {"kind": "contour", "field": "velocity", "surfaces": ["plane"]},
                "frames": [{"time_s": 0.1, "npz": str(f0)}],
            }), encoding="utf-8")
            p_few = subprocess.run(
                [sys.executable, str(WORKER), "animate", "--spec", str(too_few), "--out", str(root / "out_few")],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_few.returncode, 0)


if __name__ == "__main__":
    unittest.main()
