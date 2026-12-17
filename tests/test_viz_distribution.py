"""Unit tests for the single field-distribution producer in the viz worker."""
from __future__ import annotations

import importlib.util
import sys
import unittest
import tempfile
from pathlib import Path

import numpy as np

WORKER = Path(__file__).resolve().parents[1] / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "render" / "fluent_viz_worker.py"
spec = importlib.util.spec_from_file_location("fluent_viz_worker_under_test", WORKER)
worker = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = worker
spec.loader.exec_module(worker)


def _policy(**changes: object) -> dict:
    policy = dict(worker.DISTRIBUTION_DEFAULTS)
    policy["declared_in"] = "worker.default"
    policy.update(changes)
    return policy


class DistributionTests(unittest.TestCase):
    def test_quantiles_and_both_endpoint_definitions(self) -> None:
        values = np.array([0.0, 0.1, 5.0, 9.9, 10.0, -3.0, np.nan])
        policy = _policy(endpoint_fraction=0.1, quantile_probabilities=[0.0, 0.5, 1.0])
        record, finite = worker.distribution_metrics(values, "cell", policy, [0.0, 10.0], "explicit")
        self.assertEqual(record["finite_count"], 6)
        self.assertEqual(record["non_finite_count"], 1)
        self.assertEqual(record["data_range"], [-3.0, 10.0])
        self.assertEqual(record["quantiles"]["values"], [-3.0, 2.55, 10.0])
        # 0.0 and 0.1 lie in the low band; 9.9 and 10.0 in the high band;
        # -3.0 is outside the display range and counts only as clipped.
        self.assertAlmostEqual(record["near_low_fraction"], 2 / 6, places=5)
        self.assertAlmostEqual(record["near_high_fraction"], 2 / 6, places=5)
        self.assertAlmostEqual(record["clipped_below_fraction"], 1 / 6, places=5)
        self.assertEqual(record["clipped_above_fraction"], 0.0)
        self.assertEqual(record["association"], "cell")
        self.assertEqual(record["sampling_weight"], "equal-per-sample")
        self.assertIn("explicit", record["endpoint_definition"])
        self.assertEqual(finite.size, 6)

    def test_constant_field_has_no_division_by_zero(self) -> None:
        record, _ = worker.distribution_metrics([5.0] * 4, "node", _policy())
        self.assertTrue(record["constant_field"])
        self.assertIsNone(record["near_low_fraction"])
        self.assertIsNone(record["near_high_fraction"])
        self.assertEqual(record["untested_reason"], "constant_field")
        self.assertEqual(record["finite_count"], 4)

    def test_no_finite_samples_stays_untested(self) -> None:
        record, finite = worker.distribution_metrics([np.nan, np.inf], "cell", _policy())
        self.assertEqual(finite.size, 0)
        self.assertEqual(record["finite_count"], 0)
        self.assertEqual(record["untested_reason"], "no_finite_samples")
        self.assertIsNone(record["data_range"])
        self.assertIsNone(record["quantiles"])

    def test_policy_is_declared_before_results(self) -> None:
        policy = worker.distribution_policy(
            {"name": "p", "distribution": {"endpoint_fraction": 0.05, "near_endpoint_warn_fraction": 0.3}}
        )
        self.assertEqual(policy["endpoint_fraction"], 0.05)
        self.assertEqual(policy["near_endpoint_warn_fraction"], 0.3)
        self.assertEqual(policy["declared_in"], "scene.distribution")
        self.assertEqual(worker.distribution_policy({"name": "p"})["declared_in"], "worker.default")

    def test_multi_surface_receipt_preserves_non_finite_count(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = []
            for index, value in enumerate((0.0, float("nan"), 10.0)):
                name = f"face-{index}"
                np.savez(root / f"{name}.npz", vertices=np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]]) + [index, 0, 0],
                         connectivity=[3, 0, 1, 2], values=[value])
                sources.append({"surface": name, "npz": f"{name}.npz"})
            entry = {"scene": {"kind": "contour", "name": "pressure", "field": "SV_P", "view": "xy", "size": [240, 180]},
                     "range": [0.0, 10.0], "surfaces": sources}
            manifest = {"scenes": [entry], "case": {"sha256": "a" * 64}, "data": {"sha256": "b" * 64}}
            measured = worker.render(manifest, root, root, ["png"])["receipts"][0]["distribution"]
        self.assertEqual((measured["total_count"], measured["finite_count"], measured["non_finite_count"]), (3, 2, 1))
        self.assertEqual(measured["data_range"], [0.0, 10.0])

    def test_colored_line_receipt_uses_nodes_not_segments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            np.savez(root / "line.npz", vertices=[[0., 0., 0.], [1., 0., 0.], [2., 1., 0.], [3., 1., 0.]],
                     connectivity=[2, 0, 1, 2, 1, 2, 2, 2, 3], values=[2., 3., 4., 6.])
            scene = {"kind": "contour", "name": "line", "field": "speed", "view": "xy",
                     "size": [320, 240], "line_width": 4}
            entry = {"scene": scene, "range": [2., 6.],
                     "surfaces": [{"surface": "stream", "npz": "line.npz", "association": "node"}]}
            manifest = {"scenes": [entry], "case": {"sha256": "a" * 64}, "data": {"sha256": "b" * 64}}
            receipt = worker.render(manifest, root, root, ["png"])["receipts"][0]
        self.assertEqual(receipt["distribution"]["association"], "node")
        self.assertEqual(receipt["distribution"]["finite_count"], 4)
        self.assertEqual(receipt["distribution"]["data_range"], [2., 6.])

    def test_contour_defaults_to_smooth_nodal_while_keeping_raw_distribution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pts = np.array([
                [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
                [3.0, 0.0, 0.0], [3.0, 1.0, 0.0],
            ], dtype=float)
            conn = np.array([4, 0, 1, 2, 3, 4, 1, 4, 5, 2], dtype=int)
            np.savez(root / "cells.npz", vertices=pts, connectivity=conn, values=np.array([10.0, 40.0]))
            manifest_default = {
                "scenes": [{
                    "scene": {"kind": "contour", "name": "s_smooth", "field": "vel", "view": "xy", "size": [240, 180]},
                    "range": [10.0, 40.0],
                    "surfaces": [{"surface": "sec", "npz": "cells.npz"}],
                }],
                "case": {"sha256": "a" * 64},
                "data": {"sha256": "b" * 64},
            }
            rec_default = worker.render(manifest_default, root, root, ["png"])["receipts"][0]
            self.assertEqual(rec_default["shading_mode"], "smooth-nodal (area-weighted cell-to-point)")
            self.assertEqual(rec_default["distribution"]["association"], "cell")
            self.assertEqual(rec_default["distribution"]["finite_count"], 2)

            manifest_flat = {
                "scenes": [{
                    "scene": {"kind": "contour", "name": "s_flat", "field": "vel", "view": "xy", "size": [240, 180], "smooth": False},
                    "range": [10.0, 40.0],
                    "surfaces": [{"surface": "sec", "npz": "cells.npz"}],
                }],
                "case": {"sha256": "a" * 64},
                "data": {"sha256": "b" * 64},
            }
            rec_flat = worker.render(manifest_flat, root, root, ["png"])["receipts"][0]
            self.assertEqual(rec_flat["shading_mode"], "flat-cell")
            self.assertEqual(rec_default["distribution"]["min_location"], [0.5, 0.5, 0.0])
            self.assertEqual(rec_default["distribution"]["max_location"], [2.0, 0.5, 0.0])

    def test_mesh_kind_reports_surface_geometry_sliver_aspect_and_coords(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Tri 0: regular (1,1,sqrt(2)), Tri 1: sliver with aspect ratio ~20
            pts = np.array([
                [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0],
                [5.0, 0.0, 0.0], [7.0, 0.0, 0.0], [6.0, 0.1, 0.0],
            ], dtype=float)
            conn = np.array([3, 0, 1, 2, 3, 3, 4, 5], dtype=int)
            np.savez(root / "sliver.npz", vertices=pts, connectivity=conn)
            manifest = {
                "scenes": [{
                    "scene": {"kind": "mesh", "name": "surf_check", "surfaces": ["wall"], "view": "xy", "edges": True, "size": [240, 180]},
                    "surfaces": [{"surface": "wall", "npz": "sliver.npz"}],
                }],
                "case": {"sha256": "a" * 64},
                "data": {"sha256": "b" * 64},
            }
            rec = worker.render(manifest, root, root, ["png"])["receipts"][0]
            geom = rec["mesh_geometry"]
            self.assertEqual(geom["source"], "surface-geometry-check")
            self.assertEqual(geom["element_types"], {"triangle": 2})
            self.assertAlmostEqual(geom["face_aspect_ratio_max"], 2.0 / (1.01 ** 0.5), places=3)
            self.assertAlmostEqual(geom["worst_aspect_location"][0], 6.0, places=5)
            self.assertAlmostEqual(geom["worst_aspect_location"][1], 0.1 / 3.0, places=4)

    def test_figure_qc_manifest_emits_visual_audit_warnings(self) -> None:
        import json
        import subprocess
        from types import SimpleNamespace

        qc_mod_path = Path(__file__).resolve().parents[1] / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks" / "figure_qc.py"
        qc_spec = importlib.util.spec_from_file_location("figure_qc_under_test", qc_mod_path)
        qc_mod = importlib.util.module_from_spec(qc_spec)
        assert qc_spec.loader is not None
        qc_spec.loader.exec_module(qc_mod)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            from PIL import Image

            png = root / "flat.png"
            Image.new("RGB", (600, 400), (200, 200, 200)).save(png)
            manifest = {
                "scenes": [{
                    "scene": {"name": "flat", "kind": "contour", "field": "p", "surfaces": ["wall"], "print_inches": 1.0},
                    "surfaces": [],
                }]
            }
            receipt = {
                "receipts": [{
                    "scene": "flat",
                    "kind": "contour",
                    "field": "p",
                    "surfaces": ["wall"],
                    "files": [str(png)],
                    "shading_mode": "flat-cell",
                    "welded_duplicate_vertices": 5,
                    "outline_loops": 2,
                    "distribution": {
                        "finite_count": 4,
                        "quantiles": {"probabilities": [0.0, 1.0], "values": [1.0, 4.0]},
                        "near_low_fraction": 0.1,
                        "near_high_fraction": 0.1,
                        "association": "cell",
                        "sampling_weight": "equal-per-sample",
                        "endpoint_definition": "0.02 span",
                    },
                    "distribution_policy": {"near_endpoint_warn_fraction": 0.15},
                }]
            }
            m_path = root / "manifest.json"
            r_path = root / "render-receipt.json"
            out_path = root / "qc.json"
            m_path.write_text(json.dumps(manifest), encoding="utf-8")
            r_path.write_text(json.dumps(receipt), encoding="utf-8")
            rc = qc_mod.check_manifest(SimpleNamespace(manifest=str(m_path), receipt=str(r_path), floor=600.0, tolerance=0.01, out=str(out_path)))
            self.assertEqual(rc, 0)
            payload = json.loads(out_path.read_text(encoding="utf-8"))
            warnings = set(payload["figures"][0]["warnings"])
            self.assertTrue({
                "flat_cell_shading_check_if_diagnostic",
                "welded_seam_vertices_inspect_visually",
                "multiple_outline_loops_verify_topology",
            }.issubset(warnings))


if __name__ == "__main__":
    unittest.main()
