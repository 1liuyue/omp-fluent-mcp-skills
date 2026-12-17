from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))
from omp_platform.render import fluent_viz_worker  # noqa: E402
from omp_platform.checks import viz  # noqa: E402


def _scenes(payload) -> list[dict]:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "scenes.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return viz.load_scenes(path)


class SceneContractTest(unittest.TestCase):
    def test_accepts_a_minimal_contour(self):
        scenes = _scenes({"kind": "contour", "name": "p", "surfaces": ["inlet"], "field": "SV_P"})
        self.assertEqual(scenes[0]["name"], "p")

    def test_rejects_duplicate_names(self):
        payload = [
            {"kind": "contour", "name": "p", "surfaces": ["inlet"], "field": "SV_P"},
            {"kind": "contour", "name": "p", "surfaces": ["outlet"], "field": "SV_P"},
        ]
        with self.assertRaises(SystemExit):
            _scenes(payload)

    def test_rejects_unknown_kind(self):
        with self.assertRaises(SystemExit):
            _scenes({"kind": "surface", "name": "s", "surfaces": ["wall"], "field": "SV_P"})

    def test_rejects_missing_field_for_contour(self):
        with self.assertRaises(SystemExit):
            _scenes({"kind": "contour", "name": "p", "surfaces": ["inlet"]})

    def test_accepts_a_stack_scene_with_layers(self):
        scenes = _scenes(
            {
                "kind": "stack",
                "name": "stack",
                "surfaces": ["wall"],
                "layers": [
                    {"npz": "wall.npz", "role": "wall"},
                    {"npz": "plane.npz", "role": "contour", "array": "speed"},
                ],
            }
        )
        self.assertEqual(len(scenes[0]["layers"]), 2)

    def test_validates_vector_projection_and_outline_options(self):
        ok = _scenes({
            "kind": "vector",
            "name": "v",
            "surfaces": ["plane"],
            "field": "velocity",
            "spatial_stride": 0.5,
            "spatial_bins": 20,
            "in_plane": True,
            "show_outline": True,
            "show_scalar_bar": False,
            "up": [0, 0, -1],
        })
        self.assertTrue(ok[0]["in_plane"])
        for bad in (
            {"kind": "vector", "name": "v1", "surfaces": ["p"], "field": "vel", "spatial_stride": -1},
            {"kind": "vector", "name": "v2", "surfaces": ["p"], "field": "vel", "in_plane": "yes"},
            {"kind": "vector", "name": "v3", "surfaces": ["p"], "field": "vel", "up": [0, 1]},
        ):
            with self.assertRaises(SystemExit):
                _scenes(bad)

    def test_rejects_a_stack_scene_without_layers(self):
        with self.assertRaises(SystemExit):
            _scenes({"kind": "stack", "name": "stack", "surfaces": ["wall"]})

    def test_allows_mesh_without_field(self):
        scenes = _scenes({"kind": "mesh", "name": "m", "surfaces": ["wall"]})
        self.assertNotIn("field", scenes[0])

    def test_rejects_empty_surfaces(self):
        with self.assertRaises(SystemExit):
            _scenes({"kind": "mesh", "name": "m", "surfaces": []})

    def test_rejects_unknown_view(self):
        with self.assertRaises(SystemExit):
            _scenes({"kind": "mesh", "name": "m", "surfaces": ["wall"], "view": "top"})

    def test_rejects_inverted_range(self):
        with self.assertRaises(SystemExit):
            _scenes(
                {
                    "kind": "contour",
                    "name": "p",
                    "surfaces": ["inlet"],
                    "field": "SV_P",
                    "range": [2, 1],
                }
            )


class RangeResolutionTest(unittest.TestCase):
    def _entries(self, scenes):
        return [
            {"scene": dict(scene), "surfaces": [{"surface": name, **bounds}]}
            for scene, name, bounds in scenes
        ]

    def test_own_range_uses_the_extracted_extrema(self):
        scene = {"kind": "contour", "name": "p", "surfaces": ["inlet"], "field": "SV_P"}
        entries = self._entries([(scene, "inlet", {"min": 424.0, "max": 427.0})])
        viz.resolve_ranges([scene], entries)
        self.assertEqual(entries[0]["range"], [424.0, 427.0])
        self.assertEqual(entries[0]["range_source"], "own")

    def test_shared_range_unions_scenes_with_the_same_field(self):
        scenes = [
            {"kind": "contour", "name": "a", "surfaces": ["inlet"], "field": "SV_P", "range": "shared"},
            {"kind": "contour", "name": "b", "surfaces": ["outlet"], "field": "SV_P", "range": "shared"},
            {"kind": "contour", "name": "c", "surfaces": ["wall"], "field": "SV_WALL_YPLUS_UTAU"},
        ]
        entries = self._entries(
            [
                (scenes[0], "inlet", {"min": 424.0, "max": 427.0}),
                (scenes[1], "outlet", {"min": 0.0, "max": 0.0}),
                (scenes[2], "wall", {"min": 21.4, "max": 1678.2}),
            ]
        )
        viz.resolve_ranges(scenes, entries)
        self.assertEqual(entries[0]["range"], [0.0, 427.0])
        self.assertEqual(entries[1]["range"], [0.0, 427.0])
        self.assertEqual(entries[2]["range"], [21.4, 1678.2])

    def test_explicit_range_is_kept_verbatim(self):
        scene = {"kind": "contour", "name": "p", "surfaces": ["inlet"], "field": "SV_P", "range": [-1, 1]}
        entries = self._entries([(scene, "inlet", {"min": 424.0, "max": 427.0})])
        viz.resolve_ranges([scene], entries)
        self.assertEqual(entries[0]["range"], [-1.0, 1.0])
        self.assertEqual(entries[0]["range_source"], "explicit")

    def test_shared_range_allows_canonical_unit_aliases_and_rejects_mismatch(self):
        scenes_ok = [
            {"kind": "contour", "name": "a", "surfaces": ["inlet"], "field": "SV_P", "range": "shared", "units": "Pa"},
            {"kind": "contour", "name": "b", "surfaces": ["outlet"], "field": "SV_P", "range": "shared", "units": "pascal"},
        ]
        entries_ok = self._entries([(scenes_ok[0], "inlet", {"min": 1.0, "max": 2.0}), (scenes_ok[1], "outlet", {"min": 0.0, "max": 5.0})])
        viz.resolve_ranges(scenes_ok, entries_ok)
        self.assertEqual(entries_ok[0]["range"], [0.0, 5.0])

        scenes_bad = [
            {"kind": "contour", "name": "a", "surfaces": ["inlet"], "field": "SV_T", "range": "shared", "units": "K"},
            {"kind": "contour", "name": "b", "surfaces": ["outlet"], "field": "SV_T", "range": "shared", "units": "C"},
        ]
        entries_bad = self._entries([(scenes_bad[0], "inlet", {"min": 300.0, "max": 350.0}), (scenes_bad[1], "outlet", {"min": 20.0, "max": 60.0})])
        with self.assertRaises(SystemExit):
            viz.resolve_ranges(scenes_bad, entries_bad)

        scenes_mixed = [
            {"kind": "contour", "name": "a", "surfaces": ["inlet"], "field": "SV_T", "range": "shared", "units": "K"},
            {"kind": "contour", "name": "b", "surfaces": ["outlet"], "field": "SV_T", "range": "shared"},
        ]
        entries_mixed = self._entries([(scenes_mixed[0], "inlet", {"min": 300.0, "max": 350.0}), (scenes_mixed[1], "outlet", {"min": 310.0, "max": 340.0})])
        with self.assertRaises(SystemExit):
            viz.resolve_ranges(scenes_mixed, entries_mixed)


class StackAndVectorTest(unittest.TestCase):
    def test_validate_stack_layers_rejects_mixed_source_metadata(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            verts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=float)
            conn = np.array([3, 0, 1, 2], dtype=int)
            np.savez(base / "a.npz", vertices=verts, connectivity=conn, values=np.array([1.0]))
            np.savez(base / "b.npz", vertices=verts, connectivity=conn, values=np.array([2.0]))
            scene = {
                "name": "s",
                "kind": "stack",
                "layers": [
                    {"npz": "a.npz", "role": "contour", "time_or_set": "t=1s"},
                    {"npz": "b.npz", "role": "contour", "time_or_set": "t=2s"},
                ],
            }
            with self.assertRaises(SystemExit):
                fluent_viz_worker.validate_stack_layers(scene, base)
            scene["allow_mixed_source"] = True
            fluent_viz_worker.validate_stack_layers(scene, base)

    def test_spatial_subsample_indices_picks_one_cell_per_voxel(self):
        import numpy as np
        import pyvista as pv

        pts = np.array([
            [0.0, 0.0, 0.0], [0.1, 0.0, 0.0], [0.1, 0.1, 0.0], [0.0, 0.1, 0.0],
            [0.05, 0.0, 0.0], [0.15, 0.0, 0.0], [0.15, 0.1, 0.0], [0.05, 0.1, 0.0],
            [5.0, 0.0, 0.0], [5.1, 0.0, 0.0], [5.1, 0.1, 0.0], [5.0, 0.1, 0.0],
        ], dtype=float)
        faces = np.array([4, 0, 1, 2, 3, 4, 4, 5, 6, 7, 4, 8, 9, 10, 11], dtype=int)
        mesh = pv.PolyData(pts, faces=faces)
        idx = fluent_viz_worker.spatial_subsample_indices(mesh, stride=1.0)
        self.assertEqual(len(idx), 2)
        self.assertEqual(idx[-1], 2)

    def test_spatial_poisson_min_distance_and_in_plane_vector_render(self):
        import numpy as np
        import pyvista as pv

        xs, ys = np.meshgrid(np.linspace(0.0, 2.0, 11), np.linspace(0.0, 2.0, 11))
        pts = np.column_stack((xs.ravel(), np.zeros(xs.size), ys.ravel()))
        tri_cells = []
        vecs = []
        n = 11
        for r in range(n - 1):
            for c in range(n - 1):
                i0 = r * n + c
                tri_cells.extend([3, i0, i0 + 1, i0 + n + 1, 3, i0, i0 + n + 1, i0 + n])
                vecs.extend([[1.0, 5.0, 0.5], [1.0, 5.0, 0.5]])
        conn = np.asarray(tri_cells, dtype=int)
        mesh = pv.PolyData(pts, faces=conn)
        idx = fluent_viz_worker.spatial_subsample_indices(mesh, stride=0.4)
        self.assertGreater(len(idx), 4)
        centers = np.asarray(mesh.cell_centers().points[idx], dtype=float)
        dists = np.linalg.norm(centers[:, None, :] - centers[None, :, :], axis=-1)
        np.fill_diagonal(dists, np.inf)
        self.assertGreaterEqual(float(dists.min()), 0.4 - 1e-9)

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            npz_path = base / "vec.npz"
            np.savez(npz_path, vertices=pts, connectivity=conn, vectors=np.asarray(vecs, dtype=float))
            manifest = {
                "schema_version": 1,
                "tool": "scripts/fluent_viz_worker.py",
                "stage": "extract",
                "case": {"sha256": "test-case"},
                "data": {"sha256": "test-data"},
                "scenes": [
                    {
                        "scene": {
                            "name": "vec_in_plane",
                            "kind": "vector",
                            "surfaces": ["plane"],
                            "field": "velocity",
                            "spatial_stride": 0.4,
                            "in_plane": True,
                            "show_outline": True,
                            "show_scalar_bar": False,
                            "view": "xz",
                            "size": [320, 320],
                        },
                        "surfaces": [{"surface": "plane", "npz": npz_path.name}],
                    }
                ],
            }
            out_dir = base / "out"
            receipt = fluent_viz_worker.render(manifest, base, out_dir, ["png"])
            fig_rec = receipt["receipts"][0]
            self.assertTrue(fig_rec["distribution"]["in_plane"])
            self.assertEqual(fig_rec["distribution"]["sampling_method"], "spatial-poisson")
            self.assertTrue((out_dir / "vec_in_plane.png").is_file())

    def test_welds_duplicate_seam_vertices_for_outline_and_nodal_smoothing(self):
        import numpy as np
        import pyvista as pv

        pts = np.array([
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0], [3.0, 0.0, 0.0], [3.0, 1.0, 0.0], [1.0, 1.0, 0.0],
        ], dtype=float)
        conn = np.array([4, 0, 1, 2, 3, 4, 4, 5, 6, 7], dtype=int)
        mesh = pv.PolyData(pts, faces=conn)
        outline = fluent_viz_worker._extract_boundary_outline(mesh)
        self.assertEqual(outline.n_cells, 6)
        loops = outline.connectivity()
        self.assertEqual(int(loops.cell_data["RegionId"].max() + 1), 1)

        nodal = fluent_viz_worker._area_weighted_cell_to_point(pts, conn, np.array([10.0, 40.0]))
        for idx in (1, 2, 4, 7):
            self.assertAlmostEqual(float(nodal[idx]), 30.0)

    def test_studio_stack_render_parallel_aa_and_hidden_scalar_bar(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            npz_path = base / "disc.npz"
            pts = np.array([
                [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 0.0, 1.0], [0.0, 0.0, 1.0],
            ], dtype=float)
            conn = np.array([4, 0, 1, 2, 3], dtype=int)
            np.savez(npz_path, vertices=pts, connectivity=conn, speed=np.array([12.0], dtype=float))
            manifest = {
                "case": {"path": "c.cas.h5", "sha256": "0" * 64},
                "data": {"path": "c.dat.h5", "sha256": "1" * 64},
                "scenes": [
                    {
                        "scene": {
                            "name": "bare_stack",
                            "kind": "stack",
                            "surfaces": ["disc"],
                            "view": "isometric",
                            "projection": "parallel",
                            "anti_aliasing": "ssaa",
                            "show_scalar_bar": False,
                            "show_outline": True,
                            "size": [320, 320],
                            "layers": [{"npz": npz_path.name, "role": "contour", "array": "speed", "range": [10.0, 20.0]}],
                        },
                        "surfaces": [],
                    }
                ],
            }
            out_dir = base / "out"
            receipt = fluent_viz_worker.render(manifest, base, out_dir, ["png"])
            fig_rec = receipt["receipts"][0]
            self.assertEqual(fig_rec["projection"], "parallel")
            self.assertIn(fig_rec["anti_aliasing"], ("ssaa", "fxaa"))
            self.assertFalse(fig_rec["show_scalar_bar"])
            self.assertEqual(fig_rec["outline_loops"], 1)
            self.assertTrue((out_dir / "bare_stack.png").is_file())


class ContractTest(unittest.TestCase):
    def test_installed_core_exposes_the_declared_contract(self):
        module = fluent_viz_worker.contract()
        for name in fluent_viz_worker.CONTRACT:
            self.assertTrue(hasattr(module, name), name)


class SafeNameTest(unittest.TestCase):
    def test_strips_separators_from_surface_names(self):
        self.assertEqual(
            fluent_viz_worker.safe("interior--freeparts-____-____5"),
            "interior--freeparts-____-____5",
        )
        self.assertEqual(fluent_viz_worker.safe("inlet:1"), "inlet_1")


if __name__ == "__main__":
    unittest.main()
