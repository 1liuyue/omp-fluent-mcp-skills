from __future__ import annotations

import csv
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))
from omp_platform.render import figure_composer  # noqa: E402


def _make_json_surface(path: Path, *, offset_x: float = 0.0, scale: float = 1.0, surface: str = "plane_z1"):
    xy = [[offset_x, 0.0], [1.0 + offset_x, 0.0], [1.0 + offset_x, 1.0], [offset_x, 1.0]]
    faces = [4, 0, 1, 2, 3]
    nh3 = [0.1 * scale, 0.4 * scale, 0.9 * scale, 0.5 * scale]
    u = [1.0, 1.2, 0.8, 0.9]
    v = [0.2, 0.3, -0.1, 0.1]
    path.write_text(json.dumps({"surface": surface, "xy": xy, "faces": faces, "nh3": nh3, "u": u, "v": v}), encoding="utf-8")


def _make_npz_surface(path: Path):
    pts = np.array([[0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 1.0], [0.0, 1.0, 1.0]], dtype=float)
    conn = np.array([4, 0, 1, 2, 3], dtype=int)
    vals = np.array([2.5], dtype=float)  # cell value -> auto-converted to point data
    vecs = np.array([[1.0, 0.2, 0.0]], dtype=float)
    np.savez(path, vertices=pts, connectivity=conn, values=vals, vectors=vecs)


def _make_curve_csv(path: Path):
    with path.open("w", newline="", encoding="utf-8") as handle:
        w = csv.writer(handle)
        w.writerow(["t_s", "arc_m", "nh3"])
        for i in range(16):
            t = i * 0.05
            w.writerow([f"{t:.4f}", f"{i * 0.1:.3f}", f"{1.0 + 0.5 * math.sin(2 * math.pi * 2.0 * t):.6f}"])


class FigureComposerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.case = self.base / "case.cas.h5"
        self.data = self.base / "case.dat.h5"
        self.case.write_bytes(b"cas")
        self.data.write_bytes(b"dat")
        self.mesh_json = self.base / "z1.json"
        self.mesh_other = self.base / "z2.json"
        self.mesh_npz = self.base / "z1.npz"
        self.curve_csv = self.base / "curve.csv"
        _make_json_surface(self.mesh_json)
        _make_json_surface(self.mesh_other, offset_x=2.0, scale=2.0, surface="plane_z2")
        _make_npz_surface(self.mesh_npz)
        _make_curve_csv(self.curve_csv)

    def _recipe(self, category: str, panels: list[dict], out_name: str, **extra) -> Path:
        doc = {
            "output_model": "drawn",
            "category": category,
            "source": {"case": str(self.case), "data": str(self.data)},
            "analysis_purpose": "verify A-F composition",
            "panels": panels,
            "output": out_name,
            **extra,
        }
        path = self.base / f"{out_name}.recipe.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def test_categories_a_through_f_and_figure_qc_manifest_pass(self):
        # A: overlay contour + isoline + vector + annotation on .json
        rec_a = self._recipe("A", [{
            "kind": "visual", "region": "z=1", "time": 0,
            "layers": [
                {"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "1"},
                {"type": "isoline", "data": self.mesh_json.name, "field": "nh3", "levels": [0.3, 0.7]},
                {"type": "vector", "data": self.mesh_json.name, "u": "u", "v": "v", "spatial_stride": 0.5},
                {"type": "annotation", "line": [[0, 0.5], [1, 0.5]], "label": "y=0.5"},
            ],
        }], "fig_a.png", dpi=100, print_inches=[4.0, 3.0])
        out_a = figure_composer.render(rec_a, out_dir=self.base / "out_a")
        self.assertTrue(out_a.is_file())
        qc_script = PKG_SRC / "omp_platform" / "checks" / "figure_qc.py"
        qc_proc = subprocess.run(
            [sys.executable, str(qc_script), "manifest",
             "--manifest", str(self.base / "out_a" / "manifest.json"),
             "--receipt", str(self.base / "out_a" / "render-receipt.json"),
             "--floor", "100"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(qc_proc.returncode, 0, qc_proc.stdout + qc_proc.stderr)

        # B: single curve with custom column names (unsorted xy)
        rec_b = self._recipe("B", [{
            "kind": "curve", "region": "line1", "time": 0,
            "series": [{"type": "xy", "data": self.curve_csv.name, "x_col": "arc_m", "y_col": "nh3", "label": "profile"}],
        }], "fig_b.png", dpi=80)
        self.assertTrue(figure_composer.render(rec_b, out_dir=self.base / "out_b").is_file())

        # C: multi-visual (.npz cell-to-point + embedded PNG image panel)
        rec_c = self._recipe("C", [
            {"kind": "visual", "region": "z=1", "time": 0, "layers": [{"type": "contour", "data": self.mesh_npz.name, "field": "values", "unit": "m/s"}]},
            {"kind": "image", "path": str(out_a), "title": "Embedded 3D/A"},
        ], "fig_c.png", dpi=80)
        self.assertTrue(figure_composer.render(rec_c, out_dir=self.base / "out_c").is_file())

        # D: visual + curve
        rec_d = self._recipe("D", [
            {"kind": "visual", "region": "z=1", "time": 0, "layers": [{"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "1"}]},
            {"kind": "curve", "region": "line1", "time": 0, "series": [{"type": "xy", "data": self.curve_csv.name, "x": "arc_m", "y": "nh3", "label": "y=0.5"}]},
        ], "fig_d.png", dpi=80, layout={"rows": 1, "cols": 2, "width_ratios": [2, 1]})
        self.assertTrue(figure_composer.render(rec_d, out_dir=self.base / "out_d").is_file())

        # E: histogram (no x column) + spectrum
        rec_e = self._recipe("E", [
            {"kind": "curve", "region": "line1", "time": 0, "series": [{"type": "histogram", "data": self.curve_csv.name, "y_col": "nh3", "bins": 5, "label": "hist"}]},
            {"kind": "curve", "region": "line1", "time": 0, "series": [{"type": "spectrum", "data": self.curve_csv.name, "x_col": "t_s", "y_col": "nh3", "label": "fft"}]},
        ], "fig_e.png", dpi=80)
        self.assertTrue(figure_composer.render(rec_e, out_dir=self.base / "out_e").is_file())

        # F: synthesis reusing D + bar
        rec_f = self._recipe("F", [
            {"kind": "visual", "region": "z=1", "time": 0, "layers": [{"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "1"}]},
            {"kind": "curve", "region": "line1", "time": 0, "series": [{"type": "bar", "data": self.curve_csv.name, "x_col": "arc_m", "y_col": "nh3", "label": "bar"}]},
        ], "fig_f.png", dpi=80)
        self.assertTrue(figure_composer.render(rec_f, out_dir=self.base / "out_f").is_file())

    def test_overlay_mismatch_and_unit_conflict_and_single_load_cache(self):
        # Overlay coordinate/surface mismatch rejected
        bad_overlay = {
            "output_model": "drawn",
            "category": "A",
            "panels": [{
                "kind": "visual", "region": "z", "time": 0,
                "layers": [
                    {"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "1"},
                    {"type": "isoline", "data": self.mesh_other.name, "field": "nh3"},
                ],
            }],
            "output": "bad.png",
        }
        with self.assertRaisesRegex(ValueError, "Overlay coordinates or surface differ"):
            figure_composer.validate_recipe(bad_overlay, self.base)

        # Shared colorbar unit conflict rejected
        bad_units = {
            "output_model": "drawn",
            "category": "C",
            "panels": [
                {"kind": "visual", "region": "z1", "time": 0, "layers": [{"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "1"}]},
                {"kind": "visual", "region": "z2", "time": 0, "layers": [{"type": "contour", "data": self.mesh_other.name, "field": "nh3", "unit": "%"}]},
            ],
            "output": "bad_units.png",
        }
        with self.assertRaisesRegex(ValueError, "Incompatible or mixed units"):
            figure_composer.validate_recipe(bad_units, self.base)

        # Single-load caching: same surface referenced twice in one render() triangulates only once
        rec = self._recipe("A", [{
            "kind": "visual", "region": "z=1", "time": 0,
            "layers": [
                {"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "1"},
                {"type": "isoline", "data": self.mesh_json.name, "field": "nh3"},
            ],
        }], "cached.png", dpi=80)
        with patch.object(figure_composer, "_load_json_surface", wraps=figure_composer._load_json_surface) as spy:
            figure_composer.render(rec, out_dir=self.base / "out_cached")
            self.assertEqual(spy.call_count, 1)

        # Verify area-weighted cell-to-point, tricontourf/tripcolor, and constant field safety
        pts = np.array([
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [3.0, 0.0, 0.0], [3.0, 1.0, 0.0],
        ], dtype=float)
        faces = np.array([4, 0, 1, 2, 3, 4, 1, 4, 5, 2], dtype=int)
        # Cell 0 area=1.0 (val=10), Cell 1 area=2.0 (val=40); shared nodes 1,2 get (1*10 + 2*40)/3 = 30.0
        nodal = figure_composer._area_weighted_cell_to_point(pts, faces, np.array([10.0, 40.0]))
        self.assertAlmostEqual(float(nodal[1]), 30.0)
        self.assertAlmostEqual(float(nodal[2]), 30.0)
        self.assertAlmostEqual(float(nodal[0]), 10.0)

        const_json = self.base / "const.json"
        const_json.write_text(json.dumps({
            "surface": "const_s",
            "xy": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
            "faces": [4, 0, 1, 2, 3],
            "val": [5.0, 5.0, 5.0, 5.0],
        }), encoding="utf-8")
        rec_trip = self._recipe("A", [{
            "kind": "visual", "region": "const", "time": 0,
            "layers": [{"type": "contour", "data": const_json.name, "field": "val", "unit": "1", "cmap": "viridis", "render_mode": "tripcolor"}],
        }], "const_trip.png", dpi=80)
        self.assertTrue(figure_composer.render(rec_trip, out_dir=self.base / "out_const").is_file())
        receipt_cached = json.loads((self.base / "out_cached" / "render-receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt_cached["receipts"][0]["contour_render_mode"], ["tricontourf"])
        receipt_const = json.loads((self.base / "out_const" / "render-receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt_const["receipts"][0]["contour_render_mode"], ["tripcolor"])

    def test_categorical_bar_unified_hist_outline_clabel_and_poisson2d(self):
        # 2D Poisson-disk thinning must enforce pairwise distance >= stride
        gx, gy = np.meshgrid(np.linspace(0.0, 2.0, 21), np.linspace(0.0, 2.0, 21))
        pts_x, pts_y = gx.ravel(), gy.ravel()
        picked = figure_composer._spatial_2d_subsample(pts_x, pts_y, 0.45)
        self.assertGreater(len(picked), 5)
        sel = np.column_stack((pts_x[picked], pts_y[picked]))
        dists = np.linalg.norm(sel[:, None, :] - sel[None, :, :], axis=-1)
        np.fill_diagonal(dists, np.inf)
        self.assertGreaterEqual(float(dists.min()), 0.45 - 1e-9)

        # Categorical string bar CSV + unified dual-histogram + clabel + outline + unit colorbar
        cat_csv = self.base / "cat_bar.csv"
        cat_csv.write_text("scheme,err\nPitot-8,1.5\nGJ-4ch,-1.2\n", encoding="utf-8")
        hist_a = self.base / "hist_a.csv"
        hist_b = self.base / "hist_b.csv"
        hist_a.write_text("v\n" + "\n".join(str(x) for x in np.linspace(1.0, 5.0, 25)) + "\n", encoding="utf-8")
        hist_b.write_text("v\n" + "\n".join(str(x) for x in np.linspace(2.0, 6.0, 25)) + "\n", encoding="utf-8")

        rec_polish = self._recipe("F", [
            {
                "kind": "visual", "region": "z=1", "time": 0, "outline": True,
                "layers": [
                    {"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "kg/kg"},
                    {"type": "isoline", "data": self.mesh_json.name, "field": "nh3", "levels": [0.25, 0.5, 0.75], "clabel": True},
                ],
            },
            {
                "kind": "curve", "region": "hist", "time": 0, "legend_bbox": [0.0, 0.86],
                "series": [
                    {"type": "histogram", "data": hist_a.name, "y_col": "v", "bins": 10, "label": "A"},
                    {"type": "histogram", "data": hist_b.name, "y_col": "v", "bins": 10, "label": "B"},
                ],
            },
            {
                "kind": "curve", "region": "bars", "time": 0, "zero_line": True, "annotate_bars": True,
                "series": [{"type": "bar", "data": cat_csv.name, "x_col": "scheme", "y_col": "err", "annotate": True}],
            },
        ], "polish.png", dpi=100, analysis_purpose="Verify polish defaults")
        out_png = figure_composer.render(rec_polish, out_dir=self.base / "out_polish")
        self.assertTrue(out_png.is_file())
        self.assertGreater(out_png.stat().st_size, 0)

        # Duplicate coincident seam vertices: outer boundary has 6 edges (no internal seam) & continuous nodal avg
        dup_pts = np.array([
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0], [3.0, 0.0, 0.0], [3.0, 1.0, 0.0], [1.0, 1.0, 0.0],
        ], dtype=float)
        dup_conn = np.array([4, 0, 1, 2, 3, 4, 4, 5, 6, 7], dtype=int)
        dup_tris = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]], dtype=int)
        b_edges = figure_composer._boundary_edges(dup_tris, dup_pts[:, :2])
        self.assertEqual(len(b_edges), 6)
        nodal_dup = figure_composer._area_weighted_cell_to_point(dup_pts, dup_conn, np.array([10.0, 40.0]))
        for idx in (1, 2, 4, 7):
            self.assertAlmostEqual(float(nodal_dup[idx]), 30.0)

        # 2D vector color_by shared colorbar + Matplotlib render_animation on duplicate-seam NPZs
        anim_frames = []
        for idx_f, scale in enumerate((1.0, 2.0)):
            npz_f = self.base / f"anim_{idx_f}.npz"
            np.savez(
                npz_f,
                vertices=dup_pts,
                connectivity=dup_conn,
                speed=np.array([5.0 * scale, 10.0 * scale]),
                velocity=np.array([[1.0, 0.0, 0.0], [2.0, 1.0, 0.0]]) * scale,
            )
            anim_frames.append({"label": f"step {idx_f}", "npz": npz_f.name})
        vec_rec = self._recipe("C", [
            {
                "kind": "visual", "region": "f0", "time": 0, "plane": "xy",
                "layers": [{"type": "vector", "data": "anim_0.npz", "u": "velocity_u", "v": "velocity_v", "color_by": "speed", "unit": "m/s", "bar_label": "Speed magnitude |V| [m/s]", "cmap": "coolwarm", "stride": 1}],
            },
            {
                "kind": "visual", "region": "f1", "time": 1, "plane": "xy",
                "layers": [{"type": "vector", "data": "anim_1.npz", "u": "velocity_u", "v": "velocity_v", "color_by": "speed", "unit": "m/s", "bar_label": "Speed magnitude |V| [m/s]", "cmap": "coolwarm", "stride": 1}],
            },
        ], "vec_color_by.png", dpi=100)
        self.assertTrue(figure_composer.render(vec_rec, out_dir=self.base / "out_vec_cb").is_file())

        anim_spec = self.base / "anim_spec.json"
        anim_spec.write_text(json.dumps({
            "animation_kind": "parameter-sweep",
            "name": "mpl_sweep",
            "scene": {"field": "speed", "plane": "xy", "bar_format": "%.1f", "dpi": 100, "print_inches": [4.0, 3.0]},
            "frames": anim_frames,
        }), encoding="utf-8")
        gif_path = figure_composer.render_animation(anim_spec, out_dir=self.base / "out_anim")
        self.assertTrue(gif_path.is_file())
        anim_receipt = json.loads((self.base / "out_anim" / "animation-receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(anim_receipt["frames"][0]["welded_duplicate_vertices"], 2)
        self.assertEqual(anim_receipt["frames"][0]["outline_loops"], 1)

    def test_vector_invert_y_data_angles_shared_scale_quiverkey_and_cmap_slice(self):
        # Synthetic swirl on xz-plane: left (x<0) has +vz (downward when invert_y=True),
        # right (x>0) has -vz (upward when invert_y=True), plus strong axial vy making 3D speed > |V_xz|.
        gx, gz = np.meshgrid(np.linspace(-2.0, 2.0, 9), np.linspace(-2.0, 2.0, 9))
        pts = np.column_stack((gx.ravel(), np.full(gx.size, 40.0), gz.ravel()))
        tris = []
        for r in range(8):
            for c in range(8):
                i0 = r * 9 + c
                tris.append([3, i0, i0 + 1, i0 + 10])
                tris.append([3, i0, i0 + 10, i0 + 9])
        conn = np.asarray(tris, dtype=int).ravel()
        vx = 2.0 * pts[:, 2]
        vz = -2.0 * pts[:, 0]
        vy = np.full(len(pts), 15.0)
        vel = np.column_stack((vx, vy, vz))
        spd = np.linalg.norm(vel, axis=1)
        swirl_npz = self.base / "swirl_xz.npz"
        np.savez(swirl_npz, vertices=pts, connectivity=conn, velocity=vel, speed=spd)

        cmap_sliced = figure_composer._resolve_cmap("plasma[0.05:0.84]")
        cmap_full = figure_composer._resolve_cmap("plasma")
        lum = lambda rgba: 0.2126 * rgba[0] + 0.7152 * rgba[1] + 0.0722 * rgba[2]
        self.assertLess(lum(cmap_sliced(1.0)), lum(cmap_full(1.0)) - 0.15)

        rec = self._recipe("C", [
            {
                "kind": "visual", "region": "y40_a", "time": 0, "plane": "xz", "invert_y": True,
                "layers": [{
                    "type": "vector", "data": swirl_npz.name, "u": "velocity_u", "v": "velocity_v",
                    "color_by": "velocity_in_plane_mag", "unit": "m/s",
                    "bar_label": "In-Plane Speed |V_xz| [m/s]", "cmap": "plasma[0.05:0.84]",
                    "stride": 2, "boundary_margin": 0.05,
                }],
            },
            {
                "kind": "visual", "region": "y40_b", "time": 0, "plane": "xz", "invert_y": True,
                "layers": [{
                    "type": "vector", "data": swirl_npz.name, "u": "velocity_u", "v": "velocity_v",
                    "color_by": "velocity_in_plane_mag", "unit": "m/s",
                    "bar_label": "In-Plane Speed |V_xz| [m/s]", "cmap": "plasma[0.05:0.84]",
                    "spatial_stride": 0.9, "boundary_margin": 0.05,
                }],
            },
        ], "swirl_ab.png", dpi=100)

        captured_kw: list[dict] = []
        import matplotlib.axes

        orig_quiver = matplotlib.axes.Axes.quiver

        def _spy_quiver(self_ax, *args, **kwargs):
            captured_kw.append(dict(kwargs))
            return orig_quiver(self_ax, *args, **kwargs)

        with patch.object(matplotlib.axes.Axes, "quiver", _spy_quiver):
            out = figure_composer.render(rec, out_dir=self.base / "out_swirl")
        self.assertTrue(out.is_file())
        self.assertEqual(len(captured_kw), 2)
        for kw in captured_kw:
            self.assertEqual(kw["angles"], "xy")
            self.assertEqual(kw["scale_units"], "xy")
            self.assertEqual(kw["pivot"], "mid")
            self.assertGreater(kw["scale"], 0.0)
        self.assertAlmostEqual(captured_kw[0]["scale"], captured_kw[1]["scale"])

        receipt = json.loads((self.base / "out_swirl" / "render-receipt.json").read_text(encoding="utf-8"))
        item = receipt["receipts"][0]
        self.assertEqual(item["warnings"], [])
        self.assertAlmostEqual(item["shared_vector_scale"], captured_kw[0]["scale"], places=5)
        qmv = item["vectors"][0]["quadrant_mean_vectors"]
        # Under invert_y=True: left has +vz (>0) -> screen_dy < 0 (downward); right has -vz (<0) -> screen_dy > 0 (upward)
        self.assertGreater(qmv["left"]["mean_v"], 0.0)
        self.assertLess(qmv["left"]["screen_dy"], 0.0)
        self.assertLess(qmv["right"]["mean_v"], 0.0)
        self.assertGreater(qmv["right"]["screen_dy"], 0.0)
        self.assertIsNotNone(item["vectors"][1]["quiverkey"])

    def test_vector_guardrails_reject_uv_and_emit_qc_warnings(self):
        gx, gz = np.meshgrid(np.linspace(-1.0, 1.0, 5), np.linspace(-1.0, 1.0, 5))
        pts = np.column_stack((gx.ravel(), np.full(gx.size, 40.0), gz.ravel()))
        tris = [[3, r * 5 + c, r * 5 + c + 1, r * 5 + c + 6] for r in range(4) for c in range(4)]
        conn = np.asarray(tris, dtype=int).ravel()
        vel = np.column_stack((pts[:, 2], np.full(len(pts), 15.0), -pts[:, 0]))
        spd = np.linalg.norm(vel, axis=1)
        npz_path = self.base / "guard_xz.npz"
        np.savez(npz_path, vertices=pts, connectivity=conn, velocity=vel, speed=spd)

        bad_uv = {
            "output_model": "drawn",
            "category": "A",
            "panels": [{
                "kind": "visual", "region": "y40", "time": 0, "plane": "xz", "invert_y": True,
                "layers": [{"type": "vector", "data": npz_path.name, "u": "velocity_u", "v": "velocity_v", "angles": "uv"}],
            }],
            "output": "bad_uv.png",
        }
        with self.assertRaisesRegex(ValueError, "angles='uv' is forbidden"):
            figure_composer.validate_recipe(bad_uv, self.base)

        bad_scale = {
            "output_model": "drawn",
            "category": "C",
            "panels": [
                {"kind": "visual", "region": "a", "time": 0, "plane": "xz",
                 "layers": [{"type": "vector", "data": npz_path.name, "u": "velocity_u", "v": "velocity_v", "scale": 10.0}]},
                {"kind": "visual", "region": "b", "time": 0, "plane": "xz",
                 "layers": [{"type": "vector", "data": npz_path.name, "u": "velocity_u", "v": "velocity_v", "scale": 25.0}]},
            ],
            "output": "bad_scale.png",
        }
        with self.assertRaisesRegex(ValueError, "Conflicting or partial explicit vector scale"):
            figure_composer.validate_recipe(bad_scale, self.base)

        warn_rec = self._recipe("A", [{
            "kind": "visual", "region": "y40", "time": 0, "plane": "xz",
            "layers": [{
                "type": "vector", "data": npz_path.name, "u": "velocity_u", "v": "velocity_v",
                "color_by": "speed", "unit": "m/s", "bar_label": "Velocity [m/s]", "cmap": "viridis", "stride": 2,
            }],
        }], "warn_vec.png", dpi=100, print_inches=[4.0, 3.0])
        out_dir = self.base / "out_warn"
        with self.assertRaisesRegex(ValueError, "bright_cmap_endpoint_on_white_vector_background"):
            figure_composer.render(warn_rec, out_dir=out_dir)
        self.assertFalse((out_dir / "warn_vec.png").exists())
        labeled = self._recipe("A", [{
            "kind": "visual", "region": "y40", "time": 0, "plane": "xz",
            "layers": [{
                "type": "vector", "data": npz_path.name, "u": "velocity_u", "v": "velocity_v",
                "color_by": "speed", "unit": "m/s", "bar_label": "Speed magnitude |V| [m/s]",
                "cmap": "coolwarm", "stride": 2,
            }],
        }], "labeled_vec.png", dpi=100, print_inches=[4.0, 3.0])
        self.assertTrue(figure_composer.render(labeled, out_dir=self.base / "out_labeled_vec").is_file())

    def test_journal_presets_tiff_center_zero_uncertainty_and_image_colorbar(self):
        from PIL import Image

        # 1. Signed diverging field with center_zero=True -> TwoSlopeNorm symmetric around 0 + PDF & RGB LZW-TIFF
        signed_json = self.base / "signed.json"
        signed_json.write_text(json.dumps({
            "surface": "signed_plane",
            "xy": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
            "faces": [4, 0, 1, 2, 3],
            "vz": [-3.0, -1.0, 9.0, 2.0],
        }), encoding="utf-8")

        unc_csv = self.base / "unc.csv"
        unc_csv.write_text(
            "d_m,vel,err,lo,hi\n0.1,10.0,0.8,9.0,11.2\n0.5,14.0,1.0,12.8,15.4\n1.0,12.0,0.6,11.2,12.9\n",
            encoding="utf-8",
        )
        img_panel_path = self.base / "bare_3d.png"
        Image.new("RGB", (120, 90), (240, 244, 248)).save(img_panel_path)

        rec = self._recipe("F", [
            {
                "kind": "visual", "region": "y40", "time": 0, "plane": "xy",
                "layers": [{
                    "type": "contour", "data": signed_json.name, "field": "vz",
                    "unit": "m/s", "cmap": "RdBu_r", "center_zero": True,
                }],
            },
            {
                "kind": "image", "path": img_panel_path.name, "title": "3D View",
                "colorbar": {
                    "field": "vz", "unit": "m/s", "range": [-9.0, 9.0],
                    "cmap": "RdBu_r", "center_zero": True,
                },
            },
            {
                "kind": "curve", "region": "line", "time": 0,
                "redundant_encoding": True, "clean_spines": True,
                "series": [
                    {"type": "xy", "data": unc_csv.name, "x_col": "d_m", "y_col": "vel",
                     "yerr_col": "err", "error_definition": "mean +/- 1 std", "label": "Exp"},
                    {"type": "xy", "data": unc_csv.name, "x_col": "d_m", "y_col": "vel",
                     "ylow_col": "lo", "yhigh_col": "hi", "error_definition": "GCI 95%", "label": "CFD"},
                ],
            },
        ], "pub_demo.png", journal_preset="elsevier-2col", print_inches=[7.48, 3.2], dpi=150, formats=["pdf", "png", "tiff"])
        out_pdf = figure_composer.render(rec, out_dir=self.base / "out_pub")
        self.assertEqual(out_pdf.suffix, ".pdf")
        out_tiff = self.base / "out_pub" / "pub_demo.tiff"
        self.assertTrue(out_pdf.is_file())
        self.assertTrue((self.base / "out_pub" / "pub_demo.png").is_file())
        self.assertTrue(out_tiff.is_file())
        with Image.open(out_tiff) as im:
            self.assertEqual(im.mode, "RGB")
            self.assertEqual(im.info.get("compression"), "tiff_lzw")
        receipt = json.loads((self.base / "out_pub" / "render-receipt.json").read_text(encoding="utf-8"))
        item = receipt["receipts"][0]
        self.assertEqual(item["journal_preset"], "elsevier-2col")
        self.assertEqual(item["pdf_fonttype"], 42)
        self.assertEqual(item["tiff_spec"], {"mode": "RGB", "compression": "tiff_lzw"})
        self.assertEqual(item["warnings"], [])

        # 2. A curve with an error bar and no error_definition is refused before a file is written.
        # Rainbow/jet maps, including the fluent alias, are refused before a file is written.
        warn_rec = self._recipe("D", [
            {
                "kind": "visual", "region": "y40", "time": 0, "plane": "xy",
                "layers": [{"type": "contour", "data": signed_json.name, "field": "vz", "unit": "m/s", "cmap": "viridis"}],
            },
            {
                "kind": "curve", "region": "line", "time": 0,
                "series": [{"type": "xy", "data": unc_csv.name, "x_col": "d_m", "y_col": "vel", "yerr_col": "err", "label": "NoDef"}],
            },
        ], "warn_pub.png", dpi=100)
        with self.assertRaisesRegex(ValueError, "curve_uncertainty_definition_missing"):
            figure_composer.render(warn_rec, out_dir=self.base / "out_warn_pub")
        self.assertFalse((self.base / "out_warn_pub" / "warn_pub.png").exists())
        for banned in ("jet", "rainbow", "hsv", "gist_rainbow", "fluent", "fluent_rainbow", "jet[0.2:0.8]"):
            with self.assertRaisesRegex(ValueError, "banned for publication figures"):
                figure_composer._resolve_cmap(banned)
        banned_rec = self._recipe("A", [{
            "kind": "visual", "region": "y40", "time": 0, "plane": "xy",
            "layers": [{"type": "contour", "data": signed_json.name, "field": "vz", "unit": "m/s", "cmap": "fluent"}],
        }], "banned_cmap.png", dpi=80)
        with self.assertRaisesRegex(ValueError, "fluent"):
            figure_composer.render(banned_rec, out_dir=self.base / "out_banned_cmap")
        self.assertFalse((self.base / "out_banned_cmap" / "banned_cmap.png").exists())

    def test_log_symlog_rasterize_coord_scale_insets_outside_labels_and_overlaps(self):
        from matplotlib.colors import LogNorm, SymLogNorm

        # Validate LogNorm clamping warning & SymLogNorm symmetry
        log_norm = figure_composer._build_norm(0.0, 100.0, scale_mode="log", render_warnings=(w_log := []))
        self.assertIsInstance(log_norm, LogNorm)
        self.assertIn("log_norm_clamped_nonpositive", w_log)
        rec_log_bad = self._recipe("A", [{
            "kind": "visual", "region": "z=0", "time": 0, "plane": "xy",
            "layers": [{"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "1", "scale_mode": "log", "range": [0.0, 1.0]}],
        }], "log_clamp.png", dpi=80)
        with self.assertRaisesRegex(ValueError, "log_norm_clamped_nonpositive"):
            figure_composer.render(rec_log_bad, out_dir=self.base / "out_log_bad")
        self.assertFalse((self.base / "out_log_bad" / "log_clamp.png").exists())
        rec_center = self._recipe("A", [{
            "kind": "visual", "region": "z=0", "time": 0, "plane": "xy",
            "layers": [{"type": "contour", "data": self.mesh_json.name, "field": "nh3", "unit": "1", "center_zero": True, "range": [1.0, 5.0]}],
        }], "center_miss.png", dpi=80)
        with self.assertRaisesRegex(ValueError, "center_zero_outside_data_range"):
            figure_composer.render(rec_center, out_dir=self.base / "out_center_bad")
        self.assertFalse((self.base / "out_center_bad" / "center_miss.png").exists())

        sym_norm = figure_composer._build_norm(-5.0, 100.0, scale_mode="symlog", linthresh=1.0)
        self.assertIsInstance(sym_norm, SymLogNorm)
        self.assertAlmostEqual(float(sym_norm.vmin), -100.0)
        self.assertAlmostEqual(float(sym_norm.vmax), 100.0)

        # Render log-scaled dimensionless plot with zoomed inset, rasterized contour, minor ticks, outside labels
        gx, gy = np.meshgrid(np.linspace(-2.0, 2.0, 9), np.linspace(-2.0, 2.0, 9))
        pts = np.column_stack((gx.ravel(), gy.ravel(), np.zeros(gx.size)))
        tris = []
        for r in range(8):
            for c in range(8):
                i0 = r * 9 + c
                tris.append([3, i0, i0 + 1, i0 + 10])
                tris.append([3, i0, i0 + 10, i0 + 9])
        conn = np.asarray(tris, dtype=int).ravel()
        vals = 10.0 ** (1.0 + 0.5 * (pts[:, 0] + 2.0))
        log_npz = self.base / "log_plane.npz"
        np.savez(log_npz, vertices=pts, connectivity=conn, dissipation=vals)

        rec = self._recipe("A", [{
            "kind": "visual",
            "region": "z=0",
            "time": 0,
            "plane": "xy",
            "coord_scale": 4.0,
            "minor_ticks": True,
            "xlabel": "$x/D$",
            "ylabel": "$y/D$",
            "title": "Dissipation Field",
            "layers": [{
                "type": "contour",
                "data": log_npz.name,
                "field": "dissipation",
                "unit": "1",
                "scale_mode": "log",
                "cmap": "viridis",
                "rasterize_contours": True,
            }],
            "insets": [{
                "xlim": [0.1, 0.45],
                "ylim": [0.1, 0.45],
                "bounds": [1.05, 0.58, 0.36, 0.36],
                "ec": "#ffffff",
                "lw": 0.9,
            }],
        }], "jfm_log.pdf", journal_preset="elsevier-1col", panel_label_pos="outside", formats=["pdf", "png"])
        out_dir = self.base / "out_jfm_log"
        out_pdf = figure_composer.render(rec, out_dir=out_dir)
        self.assertTrue(out_pdf.is_file())
        receipt = json.loads((out_dir / "render-receipt.json").read_text(encoding="utf-8"))
        item = receipt["receipts"][0]
        self.assertTrue(item["rasterized_contours"])
        self.assertEqual(item["layout_overlaps"], [])
        self.assertNotIn("thin_linewidth_below_0_5pt", item["warnings"])

        # Deliberate annotation collision must trigger layout_bbox_overlap_detected
        rec_col = self._recipe("A", [{
            "kind": "visual",
            "region": "z=0",
            "time": 0,
            "plane": "xy",
            "title": "Collision Check",
            "layers": [
                {"type": "contour", "data": log_npz.name, "field": "dissipation", "unit": "1"},
                {"type": "annotation", "text": "TagAlpha", "xy": [0.0, 0.0], "fontsize": 12.0},
                {"type": "annotation", "text": "TagBeta", "xy": [0.0, 0.0], "fontsize": 12.0},
            ],
        }], "overlap_test.png", panel_label_pos="inside", dpi=100)
        out_col = self.base / "out_col"
        with self.assertRaisesRegex(ValueError, "layout overlap detected"):
            figure_composer.render(rec_col, out_dir=out_col)
        self.assertFalse((out_col / "overlap_test.png").exists())
        # Linewidth below 0.5 pt and an inset covering the axes refuse the file.
        rec_thin = self._recipe("A", [{
            "kind": "visual",
            "region": "z=0",
            "time": 0,
            "plane": "xy",
            "outline_lw": 0.2,
            "layers": [{"type": "contour", "data": log_npz.name, "field": "dissipation", "unit": "1"}],
        }], "thin_test.png", dpi=100)
        with self.assertRaisesRegex(ValueError, "thin_linewidth_below_0_5pt"):
            figure_composer.render(rec_thin, out_dir=self.base / "out_thin")
        self.assertFalse((self.base / "out_thin" / "thin_test.png").exists())
        rec_inset = self._recipe("A", [{
            "kind": "visual",
            "region": "z=0",
            "time": 0,
            "plane": "xy",
            "layers": [{"type": "contour", "data": log_npz.name, "field": "dissipation", "unit": "1"}],
            "insets": [{"xlim": [0.1, 0.45], "ylim": [0.1, 0.45], "bounds": [0.58, 0.58, 0.36, 0.36]}],
        }], "inset_overlap.png", dpi=100)
        with self.assertRaisesRegex(ValueError, "inset_overlaps_visual_domain"):
            figure_composer.render(rec_inset, out_dir=self.base / "out_inset")
        self.assertFalse((self.base / "out_inset" / "inset_overlap.png").exists())

        # Dedicated zoom panel (xlim/ylim) + rect ROI annotation + explicit cbar_ticks + internal suptitle check
        rec_zoom = self._recipe("C", [
            {
                "kind": "visual",
                "region": "full",
                "time": 0,
                "plane": "xy",
                "coord_scale": 4.0,
                "layers": [
                    {"type": "contour", "data": log_npz.name, "field": "dissipation", "unit": "1",
                     "range": [10.0, 100.0], "cbar_ticks": [10, 40, 70, 100]},
                    {"type": "annotation", "rect": [-0.4, -0.4, 0.3, 0.3], "label": "ROI"},
                ],
            },
            {
                "kind": "visual",
                "region": "zoom",
                "time": 0,
                "plane": "xy",
                "coord_scale": 4.0,
                "xlim": [-0.4, -0.1],
                "ylim": [-0.4, -0.1],
                "layers": [
                    {"type": "contour", "data": log_npz.name, "field": "dissipation", "unit": "1",
                     "range": [10.0, 100.0]},
                    {"type": "isoline", "data": log_npz.name, "field": "dissipation", "levels": [30.0, 60.0],
                     "linestyle": "--", "color": "#111111", "clabel": True,
                     "clabel_manual": [[-0.25, -0.25]]},
                ],
            },
        ], "zoom_panel.png", journal_preset="elsevier-2col", caption="Avoid Internal Title", panel_label_pos="outside", dpi=100)
        out_zoom = self.base / "out_zoom"
        self.assertTrue(figure_composer.render(rec_zoom, out_dir=out_zoom).is_file())
        zoom_receipt = json.loads((out_zoom / "render-receipt.json").read_text(encoding="utf-8"))
        item_zoom = zoom_receipt["receipts"][0]
        self.assertIn("journal_figure_avoid_internal_suptitle", item_zoom["warnings"])
        self.assertFalse(item_zoom["suptitle_drawn"])
        self.assertEqual(item_zoom["deferred_caption"], "Avoid Internal Title")

        # Auto nice-rounded colorbar bounds avoid pinned bottom / hanging top limits
        auto_norm = figure_composer._build_norm(10.41, 20.62)
        self.assertAlmostEqual(float(auto_norm.vmin), 10.0)
        self.assertAlmostEqual(float(auto_norm.vmax), 22.0)

        # Mathematical geometry test: inset connectors under invert_y & invert_x must not cross ROI/inset interiors
        import matplotlib.pyplot as plt
        from matplotlib.transforms import TransformedBbox

        for inv_x, inv_y in [(False, True), (True, False), (True, True)]:
            fig, ax = plt.subplots(figsize=(4.0, 4.0), dpi=100)
            ax.set_xlim(-0.5, 0.5)
            ax.set_ylim(-0.5, 0.5)
            if inv_x:
                ax.invert_xaxis()
            if inv_y:
                ax.invert_yaxis()
            ax.set_aspect("equal")
            pnl = {
                "kind": "visual",
                "region": "inv_test",
                "invert_x": inv_x,
                "invert_y": inv_y,
                "insets": [{"xlim": [-0.45, -0.10], "ylim": [-0.42, -0.05], "bounds": [0.55, 0.05, 0.40, 0.40]}],
            }
            ins_artists = figure_composer._draw_visual_insets(ax, pnl, [], None, None, [])
            fig.canvas.draw()
            conns = [art for name, art in ins_artists if "_conn_" in name]
            self.assertEqual(len(conns), 2)
            # Every connector line segment endpoint must match outer corners on axins and roi (zero cross-swap)
            pts0 = conns[0].get_path().vertices
            pts1 = conns[1].get_path().vertices
            # Screen-space line segments should never intersect inside t in (0.01, 0.99)
            p1, p2 = pts0[0], pts0[-1]
            p3, p4 = pts1[0], pts1[-1]
            denom = (p1[0] - p2[0]) * (p3[1] - p4[1]) - (p1[1] - p2[1]) * (p3[0] - p4[0])
            if abs(denom) > 1e-6:
                t = ((p1[0] - p3[0]) * (p3[1] - p4[1]) - (p1[1] - p3[1]) * (p3[0] - p4[0])) / denom
                u = -((p1[0] - p2[0]) * (p1[1] - p3[1]) - (p1[1] - p2[1]) * (p1[0] - p3[0])) / denom
                self.assertFalse(0.01 < t < 0.99 and 0.01 < u < 0.99, f"Connectors crossed at inv=({inv_x},{inv_y})")
            plt.close(fig)

        # GridSpec spanning layout (1 tall left panel + 2 right panels) renders cleanly
        rec_gs = self.base / "gridspec_test.json"
        rec_gs.write_text(json.dumps({
            "output_model": "drawn",
            "category": "C",
            "journal_preset": "elsevier-2col",
            "print_inches": [7.48, 3.8],
            "dpi": 120,
            "formats": ["png"],
            "panel_label_pos": "outside",
            "panels": [
                {
                    "kind": "visual",
                    "region": "tall",
                    "time": 0,
                    "plane": "xy",
                    "grid": {"row": 0, "col": 0, "rowspan": 2, "colspan": 1},
                    "layers": [{"type": "contour", "data": log_npz.name, "field": "dissipation", "unit": "1", "range": [1.0, 100.0]}],
                },
                {
                    "kind": "visual",
                    "region": "top_r",
                    "time": 0,
                    "plane": "xy",
                    "grid": {"row": 0, "col": 1},
                    "layers": [{"type": "contour", "data": log_npz.name, "field": "dissipation", "unit": "1", "range": [1.0, 100.0]}],
                },
                {
                    "kind": "visual",
                    "region": "bot_r",
                    "time": 0,
                    "plane": "xy",
                    "grid": {"row": 1, "col": 1},
                    "layers": [{"type": "contour", "data": log_npz.name, "field": "dissipation", "unit": "1", "range": [1.0, 100.0]}],
                },
            ],
            "layout": {"rows": 2, "cols": 2, "width_ratios": [0.7, 1.0], "height_ratios": [1.0, 1.0]},
            "output": "gridspec_out.png",
        }), encoding="utf-8")
        out_gs = self.base / "out_gs"
        self.assertTrue(figure_composer.render(rec_gs, out_dir=out_gs).is_file())


if __name__ == "__main__":
    unittest.main()
