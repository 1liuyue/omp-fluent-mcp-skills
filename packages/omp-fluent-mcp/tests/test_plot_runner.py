from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pyfluent_mcp_compat._workers.plot_runner import run_plot_job


def _series_payload(directory: Path, *, invert_y: bool = True) -> dict:
    files = {fmt: str(directory / f"xy.{fmt}") for fmt in ("png", "pdf", "svg")}
    return {
        "mode": "series",
        "title": "Multi-series check",
        "out_png": files["png"],
        "invert_y": invert_y,
        "axes": {
            "x": {"label": "distance (m)", "units": "m", "definition": None, "inverted": False},
            "y": {
                "label": "pressure (Pa)",
                "units": "Pa",
                "definition": "gauge",
                "inverted": invert_y,
            },
        },
        "series": [
            {
                "x": [0.0, 1.0, 2.0, 3.0],
                "y": [1.0, 2.5, 1.5, 4.0],
                "label": "line series",
                "kind": "line",
                "source": "derived/ops/profile.csv",
                "x_units": "m",
                "y_units": "Pa",
            },
            {
                "x": [0.5, 1.5, 2.5],
                "y": [2.0, 1.0, 3.5],
                "label": "scatter series",
                "kind": "scatter",
                "source": "solver:monitors/pressure",
                "x_units": "m",
                "y_units": "Pa",
            },
        ],
        "files": files,
    }


class PlotRunnerUnitTest(unittest.TestCase):
    def test_run_plot_job_renders_real_agg_png_with_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            out_png = Path(directory) / "xy.png"
            payload = run_plot_job(
                {
                    "x": [0.0, 1.0, 2.0, 3.0],
                    "y": [1.0, 2.5, 1.5, 4.0],
                    "out_png": str(out_png),
                    "title": "Sample Curve",
                    "xlabel": "x (m)",
                    "ylabel": "p (Pa)",
                }
            )
            self.assertNotIn("error", payload, payload)
            self.assertTrue(out_png.is_file())
            self.assertEqual(payload["backend"], "Agg")
            self.assertEqual(payload["width"], 720)
            self.assertEqual(payload["height"], 480)
            self.assertGreater(payload["ink_pixels"], 0)
            self.assertGreater(payload["non_blank_fraction"], 0.0)
            self.assertGreater(payload["bytes"], 0)
            self.assertEqual(len(payload["x_limits"]), 2)
            self.assertEqual(len(payload["y_limits"]), 2)
            self.assertEqual(payload["mode"], "legacy")

    def test_series_renders_real_png_pdf_svg_with_provenance_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = run_plot_job(_series_payload(root))
            self.assertNotIn("error", payload, payload)
            self.assertEqual(payload["mode"], "series")
            self.assertEqual(payload["backend"], "Agg")

            for fmt in ("png", "pdf", "svg"):
                file_path = root / f"xy.{fmt}"
                self.assertTrue(file_path.is_file(), str(file_path))
                self.assertGreater(file_path.stat().st_size, 0)
                self.assertEqual(payload["files"][fmt]["bytes"], file_path.stat().st_size)
            self.assertTrue((root / "xy.pdf").read_bytes().startswith(b"%PDF"))
            svg_text = (root / "xy.svg").read_text(encoding="utf-8")
            self.assertIn("<svg", svg_text)
            self.assertIn("<path", svg_text)

            self.assertEqual(payload["width"], 720)
            self.assertEqual(payload["height"], 480)
            self.assertGreater(payload["ink_pixels"], 0)
            self.assertEqual(payload["point_count"], 7)

            axes = payload["axes"]
            self.assertEqual(axes["x"]["label"], "distance (m)")
            self.assertEqual(axes["x"]["units"], "m")
            self.assertIsNone(axes["x"]["definition"])
            self.assertEqual(axes["y"]["units"], "Pa")
            self.assertEqual(axes["y"]["definition"], "gauge")
            self.assertTrue(axes["y"]["inverted"])
            # An inverted axis renders a descending [top, bottom] limit pair.
            self.assertGreater(payload["y_limits"][0], payload["y_limits"][1])

            self.assertEqual(len(payload["series"]), 2)
            self.assertEqual(
                [item["kind"] for item in payload["series"]], ["line", "scatter"]
            )
            self.assertEqual(
                [item["label"] for item in payload["series"]],
                ["line series", "scatter series"],
            )
            self.assertEqual(
                [item["source"] for item in payload["series"]],
                ["derived/ops/profile.csv", "solver:monitors/pressure"],
            )
            for item in payload["series"]:
                self.assertIn("point_count", item)
                # Data must not be duplicated in the receipt.
                self.assertNotIn("x", item)
                self.assertNotIn("y", item)

    def test_kind_defaults_to_scatter_when_omitted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request = _series_payload(root, invert_y=False)
            request["files"] = {"png": str(root / "default.png")}
            request["series"] = [dict(request["series"][0])]
            del request["series"][0]["kind"]
            payload = run_plot_job(request)
            self.assertNotIn("error", payload, payload)
            self.assertEqual(payload["series"][0]["kind"], "scatter")
            self.assertLess(payload["y_limits"][0], payload["y_limits"][1])

    def test_unequal_length_series_are_rejected_in_the_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request = _series_payload(root)
            request["series"][0]["y"] = [1.0, 2.0]
            payload = run_plot_job(request)
            self.assertIn("error", payload, payload)
            self.assertIn("differ", payload["error"]["message"])
            self.assertFalse((root / "xy.png").exists())

    def test_line_with_repeated_x_records_a_contour_order_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request = _series_payload(root)
            request["files"] = {"png": str(root / "repeated.png")}
            request["series"] = [
                {
                    "x": [0.0, 1.0, 1.0],
                    "y": [1.0, 2.0, 3.0],
                    "kind": "line",
                    "label": "ambiguous contour",
                    "source": "inline",
                }
            ]
            payload = run_plot_job(request)
            self.assertNotIn("error", payload, payload)
            self.assertTrue(any(item["code"] == "line_series_repeated_x" for item in payload["warnings"]))

    def test_bar_histogram_spectrum_and_sort_x(self):
        import math
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # bar + sort_x line
            bar_req = {
                "mode": "series",
                "out_png": str(root / "bar.png"),
                "files": {"png": str(root / "bar.png")},
                "axes": {"x": {"label": "case", "units": "1"}, "y": {"label": "drag", "units": "N"}},
                "series": [
                    {"x": [1.0, 2.0, 3.0], "y": [10.0, 14.0, 12.0], "kind": "bar", "label": "bars", "source": "inline"},
                    {"x": [3.0, 1.0, 2.0], "y": [12.0, 10.0, 14.0], "kind": "line", "sort_x": True, "label": "trend", "source": "inline"},
                ],
            }
            bar_res = run_plot_job(bar_req)
            self.assertNotIn("error", bar_res, bar_res)
            self.assertEqual([s["kind"] for s in bar_res["series"]], ["bar", "line"])

            # histogram without x
            hist_req = {
                "mode": "series",
                "out_png": str(root / "hist.png"),
                "files": {"png": str(root / "hist.png")},
                "axes": {"x": {"label": "velocity", "units": "m/s"}, "y": {"label": "count", "units": "1"}},
                "series": [{"y": [1.0, 1.2, 1.5, 2.0, 2.2, 2.5], "kind": "histogram", "bins": 3, "label": "dist", "source": "inline"}],
            }
            hist_res = run_plot_job(hist_req)
            self.assertNotIn("error", hist_res, hist_res)
            self.assertIsNone(hist_res["x_data_limits"])
            self.assertEqual(hist_res["point_count"], 6)

            # spectrum FFT peak recovery (5 Hz sine sampled at 50 Hz over 1s)
            ts = [i * 0.02 for i in range(50)]
            ys = [2.0 + 1.5 * math.sin(2.0 * math.pi * 5.0 * t) for t in ts]
            spec_req = {
                "mode": "series",
                "out_png": str(root / "spec.png"),
                "files": {"png": str(root / "spec.png")},
                "axes": {"x": {"label": "freq", "units": "Hz"}, "y": {"label": "amp", "units": "Pa"}},
                "series": [{"x": ts, "y": ys, "kind": "spectrum", "label": "fft", "source": "inline"}],
            }
            spec_res = run_plot_job(spec_req)
            self.assertNotIn("error", spec_res, spec_res)
            self.assertAlmostEqual(spec_res["series"][0]["dominant_frequency"], 5.0, places=4)
            self.assertAlmostEqual(spec_res["series"][0]["dominant_amplitude"], 1.5, places=3)

            # non-uniform time rejected for spectrum
            bad_spec = dict(spec_req)
            bad_spec["series"] = [{"x": [0.0, 0.1, 0.3, 0.4], "y": [1.0, 2.0, 1.0, 0.0], "kind": "spectrum", "label": "bad", "source": "inline"}]
            bad_res = run_plot_job(bad_spec)
            self.assertIn("error", bad_res)

    def test_adapter_plot_custom_csv_columns(self):
        from pyfluent_mcp_compat.adapter_plot import _normalise_series

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            csv_path = root / "profile.csv"
            csv_path.write_text("arc_m,vel_ms\n0.0,1.0\n0.5,2.5\n1.0,1.5\n", encoding="utf-8")
            series_in = [
                {
                    "source": str(csv_path),
                    "label": "centerline",
                    "kind": "line",
                    "x_col": "arc_m",
                    "y_col": "vel_ms",
                },
                {
                    "source": str(csv_path),
                    "label": "vel_hist",
                    "kind": "histogram",
                    "y_col": "vel_ms",
                    "bins": 3,
                },
            ]
            # Validate line series normalization + end-to-end plot job
            norm_line, err = _normalise_series([series_in[0]], str(root), "m", "m/s")
            self.assertIsNone(err, err)
            assert norm_line is not None
            out_png = root / "custom.png"
            res = run_plot_job({
                "mode": "series",
                "out_png": str(out_png),
                "files": {"png": str(out_png)},
                "axes": {
                    "x": {"label": "arc", "units": "m"},
                    "y": {"label": "vel", "units": "m/s"},
                },
                "series": norm_line,
            })
            self.assertNotIn("error", res, res)
            self.assertEqual(res["series"][0]["x_col"], "arc_m")
            self.assertEqual(res["series"][0]["y_col"], "vel_ms")

            # Validate histogram-from-CSV without x_col
            norm_hist, err_h = _normalise_series([series_in[1]], str(root), None, "m/s")
            self.assertIsNone(err_h, err_h)
            assert norm_hist is not None
            self.assertEqual(norm_hist[0]["x"], [])
            self.assertEqual(norm_hist[0]["y"], [1.0, 2.5, 1.5])

    def test_categorical_bar_and_dual_histogram_unified_bins(self):
        from pyfluent_mcp_compat.adapter_plot import _normalise_series

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bar_csv = root / "schemes.csv"
            bar_csv.write_text("scheme,err\nPitot-8,1.6\nGJ-4ch,-1.9\n", encoding="utf-8")
            bar_series, err = _normalise_series(
                [{"source": str(bar_csv), "label": "Error", "kind": "bar", "x_col": "scheme", "y_col": "err"}],
                str(root),
                None,
                "%",
            )
            self.assertIsNone(err, err)
            assert bar_series is not None
            self.assertEqual(bar_series[0]["x_labels"], ["Pitot-8", "GJ-4ch"])

            bar_png = root / "cat_bar.png"
            bar_res = run_plot_job({
                "mode": "series",
                "out_png": str(bar_png),
                "files": {"png": str(bar_png)},
                "axes": {"x": {"label": "Scheme", "units": None}, "y": {"label": "Error", "units": "%"}},
                "ylim": [-2.8, 2.8],
                "legend_loc": "upper right",
                "annotate_bars": True,
                "series": bar_series,
            })
            self.assertNotIn("error", bar_res, bar_res)
            self.assertEqual(bar_res["series"][0]["x_labels"], ["Pitot-8", "GJ-4ch"])
            self.assertEqual(bar_res["y_limits"], [-2.8, 2.8])

            hist_png = root / "dual_hist.png"
            hist_res = run_plot_job({
                "mode": "series",
                "out_png": str(hist_png),
                "files": {"png": str(hist_png)},
                "axes": {"x": {"label": "Speed", "units": "m/s"}, "y": {"label": "Count", "units": "1"}},
                "series": [
                    {"y": [10.0, 12.0, 14.0, 15.0, 16.0], "kind": "histogram", "bins": 6, "label": "y=40 m", "source": "a"},
                    {"y": [8.0, 11.0, 13.0, 14.0, 15.0], "kind": "histogram", "bins": 6, "label": "y=80 m", "source": "b"},
                ],
            })
            self.assertNotIn("error", hist_res, hist_res)
            self.assertEqual(len(hist_res["series"]), 2)


if __name__ == "__main__":
    unittest.main()
