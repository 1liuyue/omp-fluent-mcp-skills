from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from pyfluent_mcp_compat._workers.viz_runner import qc_for_figure, run_viz_job


def _minimal_png(width: int, height: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + b"IHDR"
        + ihdr
        + b"\x00\x00\x00\x00"
        + b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )


class VizRunnerUnitTest(unittest.TestCase):
    def test_qc_for_figure_forwards_the_worker_distribution(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            # A deliberately wrong npz: the host must not re-measure the field.
            np.savez(base / "wall.npz", values=np.array([999.0]))
            png = base / "p.png"
            png.write_bytes(_minimal_png(2400, 1200))
            distribution = {
                "finite_count": 5,
                "non_finite_count": 1,
                "data_range": [-5.0, 20.0],
                "quantiles": {"probabilities": [0.0, 1.0], "values": [-5.0, 20.0]},
                "near_low_fraction": 0.2,
                "near_high_fraction": 0.2,
                "clipped_below_fraction": 0.2,
                "clipped_above_fraction": 0.2,
                "association": "cell",
                "sampling_weight": "equal-per-sample",
                "endpoint_definition": "within 0.02 of display span [0, 10]",
            }
            entry = {
                "scene": {"name": "p", "kind": "contour", "print_inches": 4.0, "dpi_floor": 600},
                "range": [0.0, 10.0],
                "range_source": "explicit",
                "surfaces": [{"surface": "wall", "npz": "wall.npz"}],
            }
            figure = {
                "scene": "p",
                "files": [str(png)],
                "range": [0.0, 10.0],
                "distribution": distribution,
            }
            qc = qc_for_figure(entry, figure, base)

        self.assertEqual(qc["distribution_status"], "TESTED")
        self.assertEqual(qc["data_range"], [-5.0, 20.0])
        self.assertEqual(qc["finite_count"], 5)
        self.assertEqual(qc["non_finite_count"], 1)
        self.assertAlmostEqual(qc["clipped_below_fraction"], 0.2)
        self.assertAlmostEqual(qc["clipped_above_fraction"], 0.2)
        self.assertEqual(qc["quantiles"], distribution["quantiles"])
        self.assertEqual(qc["effective_dpi_x"], 600.0)
        self.assertTrue(qc["dpi_ok"])
        self.assertTrue(qc["receipt_proves_export_only"])

    def test_qc_for_figure_marks_old_receipt_untested(self):
        with tempfile.TemporaryDirectory() as directory:
            entry = {"scene": {"name": "p"}, "range": [0.0, 1.0]}
            qc = qc_for_figure(entry, {"scene": "p"}, Path(directory))
        self.assertEqual(qc["distribution_status"], "UNTESTED")
        for key in ("finite_count", "near_low_fraction", "clipped_above_fraction"):
            self.assertIsNone(qc[key])

    def test_run_viz_job_resolves_shared_ranges_with_stub_worker(self):
        stub_worker = r'''
import argparse, json
from pathlib import Path
import numpy as np

def main(argv=None):
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--case"); e.add_argument("--data"); e.add_argument("--scene"); e.add_argument("--out")
    r = sub.add_parser("render")
    r.add_argument("--manifest"); r.add_argument("--out"); r.add_argument("--formats")
    args = p.parse_args(argv)
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    if args.cmd == "extract":
        scenes = json.loads(Path(args.scene).read_text(encoding="utf-8"))
        entries = []
        for idx, s in enumerate(scenes):
            vals = np.array([float(idx), float(idx + 5)], dtype=float)
            npz_name = f"{s['name']}.npz"
            np.savez(out / npz_name, values=vals)
            entries.append({"scene": s, "surfaces": [{"surface": "s", "npz": npz_name, "min": float(vals.min()), "max": float(vals.max())}]})
        (out / "manifest.json").write_text(json.dumps({"scenes": entries}), encoding="utf-8")
        return 0
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    receipts = []
    for entry in manifest["scenes"]:
        name = entry["scene"]["name"]
        png = out / f"{name}.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        low = min(r["min"] for r in entry["surfaces"]); high = max(r["max"] for r in entry["surfaces"])
        dist = {"finite_count": 2, "non_finite_count": 0, "data_range": [low, high],
                "quantiles": {"probabilities": [0.0, 1.0], "values": [low, high]},
                "near_low_fraction": 0.0, "near_high_fraction": 0.0,
                "clipped_below_fraction": 0.0, "clipped_above_fraction": 0.0,
                "association": "cell", "sampling_weight": "equal-per-sample",
                "endpoint_definition": "within 0.02 of data span"}
        receipts.append({"scene": name, "files": [str(png)], "range": entry.get("range"), "distribution": dist})
    (out / "render-receipt.json").write_text(json.dumps({"renderer": "stub", "receipts": receipts}), encoding="utf-8")
    return 0
'''
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            worker = base / "stub_worker.py"
            worker.write_text(stub_worker, encoding="utf-8")
            case = base / "a.cas.h5"
            data = base / "a.dat.h5"
            case.write_bytes(b"c")
            data.write_bytes(b"d")
            scenes = [
                {"name": "s1", "kind": "contour", "surfaces": ["s"], "field": "vel", "range": "shared"},
                {"name": "s2", "kind": "contour", "surfaces": ["s"], "field": "vel", "range": "shared"},
            ]
            scene_file = base / "scenes.json"
            scene_file.write_text(json.dumps(scenes), encoding="utf-8")
            out = base / "out"
            result = run_viz_job(
                {
                    "worker": str(worker),
                    "case": str(case),
                    "data": str(data),
                    "scene": str(scene_file),
                    "out_dir": str(out),
                    "formats": "png",
                    "rerender_only": False,
                    "manifest": "",
                }
            )
            self.assertTrue(result["ok"], result)
            figs = result["receipt"]["receipts"]
            self.assertEqual(figs[0]["range"], [0.0, 6.0])
            self.assertEqual(figs[1]["range"], [0.0, 6.0])
            self.assertEqual(figs[0]["qc_metrics"]["range_source"], "shared")
            self.assertEqual(figs[0]["qc_metrics"]["clipped_above_fraction"], 0.0)

    def test_resolve_manifest_ranges_shares_unit_aliases_and_rejects_mismatch(self):
        from pyfluent_mcp_compat._workers.viz_runner import resolve_manifest_ranges

        ok_manifest = {
            "scenes": [
                {"scene": {"name": "a", "kind": "contour", "field": "p", "range": "shared", "units": "Pa"},
                 "surfaces": [{"surface": "s1", "min": 0.0, "max": 5.0}]},
                {"scene": {"name": "b", "kind": "contour", "field": "p", "range": "shared", "units": "pascal"},
                 "surfaces": [{"surface": "s2", "min": -1.0, "max": 2.0}]},
            ]
        }
        resolve_manifest_ranges(ok_manifest)
        self.assertEqual(ok_manifest["scenes"][0]["range"], [-1.0, 5.0])

        bad_manifest = {
            "scenes": [
                {"scene": {"name": "a", "kind": "contour", "field": "T", "range": "shared", "units": "K"},
                 "surfaces": [{"surface": "s1", "min": 300.0, "max": 350.0}]},
                {"scene": {"name": "b", "kind": "contour", "field": "T", "range": "shared", "units": "C"},
                 "surfaces": [{"surface": "s2", "min": 20.0, "max": 50.0}]},
            ]
        }
        with self.assertRaisesRegex(ValueError, "incompatible/mixed units"):
            resolve_manifest_ranges(bad_manifest)

    def test_validate_scene_options_and_qc_forwarding(self):
        from pyfluent_mcp_compat.adapter_viz import _validate_scene_options
        from pyfluent_mcp_compat._workers.viz_runner import qc_for_figure

        self.assertIsNone(
            _validate_scene_options(
                {
                    "name": "vec_ok",
                    "spatial_stride": 0.5,
                    "spatial_bins": 24,
                    "smooth": True,
                    "in_plane": True,
                    "show_outline": True,
                    "show_scalar_bar": False,
                    "projection": "parallel",
                    "anti_aliasing": "ssaa",
                    "ssao": True,
                    "edl": False,
                    "transparent_background": False,
                    "up": [0, 0, -1],
                }
            )
        )
        for bad in (
            {"name": "b1", "spatial_stride": True},
            {"name": "b2", "spatial_stride": -0.5},
            {"name": "b3", "spatial_bins": 0},
            {"name": "b4", "in_plane": "yes"},
            {"name": "b5", "up": [0.0, 1.0]},
            {"name": "b6", "projection": "ortho"},
            {"name": "b7", "anti_aliasing": "taa"},
            {"name": "b8", "ssao": "yes"},
        ):
            self.assertIsNotNone(_validate_scene_options(bad), bad)

        qc = qc_for_figure(
            {"scene": {"name": "s"}, "range_source": "own"},
            {
                "range": [0.0, 10.0],
                "shading_mode": "smooth-nodal (area-weighted cell-to-point)",
                "welded_duplicate_vertices": 25,
                "outline_loops": 1,
                "mesh_geometry": {
                    "face_aspect_ratio_max": 12.5,
                    "worst_aspect_location": [1.0, 2.0, 0.0],
                    "source": "surface-geometry-check",
                },
                "distribution": {
                    "finite_count": 100,
                    "non_finite_count": 0,
                    "data_range": [0.0, 10.0],
                    "min_location": [0.1, 0.2, 0.3],
                    "max_location": [4.0, 5.0, 6.0],
                    "quantiles": {"probabilities": [0.0, 1.0], "values": [0.0, 10.0]},
                    "near_low_fraction": 0.01,
                    "near_high_fraction": 0.01,
                    "clipped_below_fraction": 0.0,
                    "clipped_above_fraction": 0.0,
                    "association": "cell",
                    "sampling_weight": "equal-per-sample",
                    "endpoint_definition": "0.02 span",
                    "constant_field": False,
                    "sampling_method": "spatial-poisson",
                    "sampled_count": 100,
                    "in_plane": True,
                },
            },
            Path("."),
        )
        self.assertEqual(qc["welded_duplicate_vertices"], 25)
        self.assertEqual(qc["outline_loops"], 1)
        self.assertEqual(qc["min_location"], [0.1, 0.2, 0.3])
        self.assertEqual(qc["max_location"], [4.0, 5.0, 6.0])
        self.assertEqual(qc["mesh_geometry"]["face_aspect_ratio_max"], 12.5)
        self.assertIn("welded_seam_vertices_inspect_visually", qc["qc_warnings"])

        qc_warn = qc_for_figure(
            {"scene": {"name": "s2"}, "range_source": "own"},
            {"shading_mode": "flat-cell", "welded_duplicate_vertices": 3, "outline_loops": 2},
            Path("."),
        )
        self.assertEqual(
            set(qc_warn["qc_warnings"]),
            {
                "flat_cell_shading_check_if_diagnostic",
                "welded_seam_vertices_inspect_visually",
                "multiple_outline_loops_verify_topology",
            },
        )
        self.assertEqual(qc["sampling_method"], "spatial-poisson")
        self.assertEqual(qc["sampled_count"], 100)
        self.assertTrue(qc["in_plane"])
        self.assertEqual(qc["shading_mode"], "smooth-nodal (area-weighted cell-to-point)")

    def test_animation_frame_uses_2d_cff_fallback(self):
        import h5py
        from unittest.mock import patch

        from omp_platform.render import fluent_viz_worker as worker

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            cas2d = base / "channel_2d.cas.h5"
            with h5py.File(cas2d, "w") as f:
                f.create_dataset("meshes/1/nodes/coords/1", data=np.zeros((6, 2), dtype=float))
            dat2d = base / "channel_2d.dat.h5"
            dat2d.write_bytes(b"")
            scene = {"name": "anim", "kind": "contour", "field": "pressure"}
            payload = [
                {
                    "record": {"surface": "2d-domain"},
                    "arrays": {"values": np.array([1.0, 2.0], dtype=float)},
                }
            ]
            with patch.object(worker, "_fetch_2d_cff_vtk", return_value=payload) as fallback, patch.object(
                worker, "open_session", side_effect=AssertionError("FileSession must not be used for 2D CFF")
            ):
                paths, source_label = worker._resolve_anim_frame_npzs(
                    {"case": str(cas2d), "data": str(dat2d)}, base, scene, 0, base / "cache"
                )
            fallback.assert_called_once()
            self.assertEqual(source_label, "channel_2d.cas.h5 / channel_2d.dat.h5")
            self.assertEqual(len(paths), 1)
            self.assertTrue(paths[0].is_file())

    def test_2d_cff_detection_and_scalar_reader(self):
        import h5py

        from omp_platform.render.fluent_viz_worker import (
            _is_2d_cff_case,
            _read_2d_cell_scalar,
        )

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            cas2d = base / "channel_2d.cas.h5"
            with h5py.File(cas2d, "w") as f:
                f.create_dataset("meshes/1/nodes/coords/1", data=np.zeros((6, 2), dtype=float))
            cas3d = base / "box_3d.cas.h5"
            with h5py.File(cas3d, "w") as f:
                f.create_dataset("meshes/1/nodes/coords/1", data=np.zeros((8, 3), dtype=float))
            legacy = base / "legacy.cas"
            legacy.write_bytes(b"not-hdf5")

            self.assertTrue(_is_2d_cff_case(cas2d))
            self.assertFalse(_is_2d_cff_case(cas3d))
            self.assertFalse(_is_2d_cff_case(legacy))

            dat2d = base / "channel_2d.dat.h5"
            with h5py.File(dat2d, "w") as f:
                f.create_dataset("results/1/phase-1/cells/SV_U/1", data=np.array([3.0, 0.0, 1.0]))
                f.create_dataset("results/1/phase-1/cells/SV_V/1", data=np.array([4.0, 2.0, 0.0]))
                f.create_dataset("results/1/phase-1/cells/SV_P/1", data=np.array([10.0, 5.0, 0.0]))

            with h5py.File(dat2d, "r") as f:
                np.testing.assert_allclose(_read_2d_cell_scalar(f, "SV_U", 3), [3.0, 0.0, 1.0])
                np.testing.assert_allclose(_read_2d_cell_scalar(f, "pressure", 3), [10.0, 5.0, 0.0])
                np.testing.assert_allclose(_read_2d_cell_scalar(f, "velocity-magnitude", 3), [5.0, 2.0, 1.0])
                with self.assertRaises(SystemExit):
                    _read_2d_cell_scalar(f, "nonexistent-field", 3)


if __name__ == "__main__":
    unittest.main()
