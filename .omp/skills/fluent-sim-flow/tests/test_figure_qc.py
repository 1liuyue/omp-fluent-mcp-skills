"""Regression tests for figure_qc, without Fluent or optional packages."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks" / "figure_qc.py"
PYTHON = sys.executable


def run_qc(*args: str) -> tuple[int, dict]:
    result = subprocess.run(
        [PYTHON, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.returncode, json.loads(result.stdout)


def png(path: Path, width: int = 600, height: int = 300) -> None:
    import zlib

    def chunk(ctype: bytes, data: bytes) -> bytes:
        return len(data).to_bytes(4, "big") + ctype + data + zlib.crc32(ctype + data).to_bytes(4, "big")

    ihdr = chunk(b"IHDR", width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00")
    raw = b"".join(b"\x00" + b"\x00" * (width * 3) for _ in range(height))
    idat = chunk(b"IDAT", zlib.compress(raw))
    iend = chunk(b"IEND", b"")
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + ihdr + idat + iend)


class ManifestTests(unittest.TestCase):
    def test_missing_scene_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            image = root / "a.png"
            png(image)
            (root / "m.json").write_text(json.dumps({"scenes": [{"scene": {"name": "a", "print_inches": 1.0}}, {"scene": {"name": "b", "print_inches": 1.0}}]}), encoding="utf-8")
            (root / "r.json").write_text(json.dumps({"receipts": [{"scene": "a", "files": [str(image)]}]}), encoding="utf-8")
            code, report = run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))
            self.assertEqual(code, 1)
            self.assertIn("missing_receipt", [issue for f in report["figures"] for issue in f["issues"]])

    def test_unknown_receipt_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "m.json").write_text(json.dumps({"scenes": []}), encoding="utf-8")
            (root / "r.json").write_text(json.dumps({"receipts": [{"scene": "not-declared", "files": []}]}), encoding="utf-8")
            code, report = run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))
            self.assertEqual(code, 1)
            self.assertEqual(report["figures"][0]["issues"], ["unexpected_receipt"])

    def test_vector_pdf_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            pdf = root / "line.pdf"
            pdf.write_bytes(b"%PDF-1.7\n% small test\n")
            (root / "m.json").write_text(json.dumps({"scenes": [{"scene": {"name": "line", "print_inches": 3.0}}]}), encoding="utf-8")
            (root / "r.json").write_text(json.dumps({"receipts": [{"scene": "line", "files": [str(pdf)]}]}), encoding="utf-8")
            code, report = run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))
            self.assertEqual(code, 0)
            self.assertEqual(report["figures"][0]["format"], "pdf")

    def test_empty_vector_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            pdf = root / "line.pdf"
            pdf.write_bytes(b"")
            (root / "m.json").write_text(json.dumps({"scenes": [{"scene": {"name": "line", "print_inches": 3.0}}]}), encoding="utf-8")
            (root / "r.json").write_text(json.dumps({"receipts": [{"scene": "line", "files": [str(pdf)]}]}), encoding="utf-8")
            code, report = run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))
            self.assertEqual(code, 1)
            self.assertIn("empty_vector_file", report["figures"][0]["issues"])


    def test_raster_stretched_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            image = root / "a.png"
            png(image, width=600, height=300)  # 2:1
            (root / "m.json").write_text(json.dumps({"scenes": [{"scene": {"name": "a", "print_inches": 3.0, "print_height_inches": 3.0}}]}), encoding="utf-8")
            (root / "r.json").write_text(json.dumps({"receipts": [{"scene": "a", "files": [str(image)]}]}), encoding="utf-8")
            code, report = run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))
            self.assertEqual(code, 1)
            self.assertIn("raster_stretched", report["figures"][0]["issues"])

    def test_svg_without_graphic_elements_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "v.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
            (root / "m.json").write_text(json.dumps({"scenes": [{"scene": {"name": "v", "print_inches": 3.0}}]}), encoding="utf-8")
            (root / "r.json").write_text(json.dumps({"receipts": [{"scene": "v", "files": [str(root / "v.svg")]}]}), encoding="utf-8")
            code, report = run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))
            self.assertEqual(code, 1)
            self.assertIn("svg_no_graphic_elements", report["figures"][0]["issues"])

    def test_svg_with_path_passes(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "v.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0 L10 10"/></svg>', encoding="utf-8")
            (root / "m.json").write_text(json.dumps({"scenes": [{"scene": {"name": "v", "print_inches": 3.0}}]}), encoding="utf-8")
            (root / "r.json").write_text(json.dumps({"receipts": [{"scene": "v", "files": [str(root / "v.svg")]}]}), encoding="utf-8")
            code, report = run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))
            self.assertEqual(code, 0)

    def test_truncated_png_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            image = root / "a.png"
            png(image)
            image.write_bytes(image.read_bytes()[:24])  # keep IHDR, drop IDAT/IEND
            (root / "m.json").write_text(json.dumps({"scenes": [{"scene": {"name": "a", "print_inches": 1.0}}]}), encoding="utf-8")
            (root / "r.json").write_text(json.dumps({"receipts": [{"scene": "a", "files": [str(image)]}]}), encoding="utf-8")
            code, report = run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))
            self.assertEqual(code, 1)
            self.assertIn(report["figures"][0]["issues"][0], ("truncated PNG", "incomplete PNG structure"))


def _dist(near_low: float = 0.01, near_high: float = 0.01) -> dict:
    return {
        "finite_count": 1000,
        "non_finite_count": 0,
        "data_range": [0.0, 10.0],
        "quantiles": {"probabilities": [0.0, 0.5, 1.0], "values": [0.0, 5.0, 10.0]},
        "near_low_fraction": near_low,
        "near_high_fraction": near_high,
        "clipped_below_fraction": 0.0,
        "clipped_above_fraction": 0.0,
        "association": "cell",
        "sampling_weight": "equal-per-sample",
        "endpoint_definition": "within 0.02 of display span [0,10]",
        "constant_field": False,
    }


def _policy(warn: float = 0.15) -> dict:
    return {"near_endpoint_warn_fraction": warn, "declared_in": "scene.distribution"}


class DistributionManifestTests(unittest.TestCase):
    def _run(self, root: Path, scene: dict, item: dict) -> tuple[int, dict]:
        image = root / f"{scene['name']}.png"
        png(image)
        item["files"] = [str(image)]
        (root / "m.json").write_text(json.dumps({"scenes": [{"scene": scene}]}), encoding="utf-8")
        (root / "r.json").write_text(json.dumps({"receipts": [item]}), encoding="utf-8")
        return run_qc("manifest", "--manifest", str(root / "m.json"), "--receipt", str(root / "r.json"))

    def test_old_receipt_without_metric_is_untested_not_failed(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            code, report = self._run(Path(raw), {"name": "a", "print_inches": 1.0}, {"scene": "a"})
        self.assertEqual(code, 0)
        self.assertEqual(report["figures"][0]["distribution"]["status"], "UNTESTED")
        self.assertEqual(report["distribution_untested"], 1)

    def test_endpoint_clustering_warns_without_failing(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            code, report = self._run(
                Path(raw),
                {"name": "a", "print_inches": 1.0, "kind": "contour"},
                {"scene": "a", "distribution": _dist(near_high=0.6), "distribution_policy": _policy()},
            )
        self.assertEqual(code, 0)
        self.assertEqual(report["figures"][0]["distribution"]["status"], "TESTED")
        self.assertIn("near_high_endpoint_fraction_above_warning", report["figures"][0]["warnings"])
        self.assertEqual(report["figures_warned"], 1)

    def test_mesh_without_colour_scale_passes(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            code, report = self._run(
                Path(raw), {"name": "a", "print_inches": 1.0, "kind": "mesh"}, {"scene": "a"}
            )
        self.assertEqual(code, 0)
        self.assertEqual(report["figures"][0]["distribution"]["status"], "N/A")

    def test_selection_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            code, report = self._run(
                Path(raw),
                {"name": "a", "print_inches": 1.0, "kind": "contour", "surfaces": ["wall"]},
                {"scene": "a", "surfaces": ["other-wall"]},
            )
        self.assertEqual(code, 1)
        self.assertIn("selection_mismatch", report["figures"][0]["issues"])

    def test_incomplete_distribution_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            code, report = self._run(
                Path(raw),
                {"name": "a", "print_inches": 1.0, "kind": "contour"},
                {"scene": "a", "distribution": {"finite_count": 5}, "distribution_policy": _policy()},
            )
        self.assertEqual(code, 1)
        self.assertIn("distribution_incomplete", report["figures"][0]["issues"])


class OutputsFigureTests(unittest.TestCase):
    def _run(self, figures: list[dict]) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            png(root / "p.png")
            (root / "outputs.json").write_text(json.dumps({"figures": figures}), encoding="utf-8")
            return run_qc("figures", "--outputs", str(root / "outputs.json"))

    def _receipt(self, root: Path, surfaces: list[str], distribution=None) -> str:
        (root / "render-receipt.json").write_text(
            json.dumps(
                {
                    "receipts": [
                        {
                            "scene": "p",
                            "files": ["p.png"],
                            "field": "SV_P",
                            "surfaces": surfaces,
                            "bar_title": "SV_P (Pa)",
                            "range": [0.0, 10.0],
                            "distribution": distribution,
                            "distribution_policy": _policy(),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        return "render-receipt.json"

    def _contour(self, **changes: object) -> dict:
        item = {
            "path": "p.png",
            "renderer": "PyVista 0.46 / VTK offscreen",
            "kind": "contour",
            "variable": "SV_P",
            "selection": "wall",
            "time_or_set": "steady",
            "location": "cell",
            "view": "xy",
            "range": {"min": 0.0, "max": 10.0},
            "clipping": {"below": 0.0, "above": 0.0},
            "units": "Pa",
            "source_data": "figures/manifest.json",
            "inspected": False,
            "inspection": None,
            "receipt": {},
        }
        item.update(changes)
        return item

    def test_missing_units_fails(self) -> None:
        code, report = self._run([self._contour(units="")])
        self.assertEqual(code, 1)
        self.assertIn("units_missing", report["figures"][0]["issues"])

    def test_caption_selection_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            png(root / "p.png")
            render = self._receipt(root, ["other-wall"], _dist())
            figure = self._contour(render_receipt=render)
            (root / "outputs.json").write_text(json.dumps({"figures": [figure]}), encoding="utf-8")
            code, report = run_qc("figures", "--outputs", str(root / "outputs.json"))
        self.assertEqual(code, 1)
        self.assertIn("selection_mismatch", report["figures"][0]["issues"])

    def test_legal_mesh_without_colourbar_passes(self) -> None:
        mesh = self._contour(kind="mesh", variable="", units="", location="", bar_title=None)
        code, report = self._run([mesh])
        self.assertEqual(code, 0, report)
        self.assertEqual(report["figures"][0]["distribution"]["status"], "N/A")

    def test_real_endpoint_clustering_is_warning_not_failure(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            png(root / "p.png")
            render = self._receipt(root, ["wall"], _dist(near_low=0.55))
            (root / "outputs.json").write_text(
                json.dumps({"figures": [self._contour(render_receipt=render)]}), encoding="utf-8"
            )
            code, report = run_qc("figures", "--outputs", str(root / "outputs.json"))
        self.assertEqual(code, 0, report)
        self.assertIn("near_low_endpoint_fraction_above_warning", report["figures"][0]["warnings"])

    def test_constant_field_has_legitimately_undefined_endpoint_bands(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            png(root / "p.png")
            dist = dict(_dist(), near_low_fraction=None, near_high_fraction=None,
                        constant_field=True, untested_reason="constant_field", data_range=[0.0, 0.0])
            render = self._receipt(root, ["wall"], dist)
            figure = self._contour(render_receipt=render)
            (root / "outputs.json").write_text(json.dumps({"figures": [figure]}), encoding="utf-8")
            code, report = run_qc("figures", "--outputs", str(root / "outputs.json"))
        self.assertEqual(code, 0, report)
        self.assertIsNone(report["figures"][0]["distribution"]["near_high_fraction"])
        self.assertIn("constant_field_endpoint_bands_undefined", report["figures"][0]["warnings"])

    def test_xy_full_response_needs_no_colourbar(self) -> None:
        receipt = {
            "status": "ok",
            "mode": "series",
            "axes": {
                "x": {"label": "x/c", "units": "dimensionless"},
                "y": {"label": "Cp", "units": "dimensionless", "definition": "relative to reference static pressure and dynamic pressure q=0.5*rho*V^2"},
            },
            "series": [
                {"source": "inline:upper", "label": "upper", "kind": "line", "point_count": 20, "x_units": "dimensionless", "y_units": "dimensionless"},
                {"source": "inline:lower", "label": "lower", "kind": "scatter", "point_count": 20},
            ],
            "files": {"png": {"path": "p.png", "bytes": 100}},
        }
        xy = self._contour(kind="xy", variable="Cp", units="dimensionless", receipt=receipt,
                           selection="inline:upper,inline:lower")
        code, report = self._run([xy])
        self.assertEqual(code, 0, report)

    def test_xy_without_series_source_fails(self) -> None:
        receipt = {
            "status": "ok",
            "mode": "series",
            "axes": {"x": {"label": "x/c", "units": "dimensionless"}, "y": {"label": "Cp", "units": "dimensionless", "definition": "ref and dynamic pressure"}},
            "series": [{"label": "upper", "kind": "line", "point_count": 20}],
        }
        xy = self._contour(kind="xy", variable="Cp", units="dimensionless", receipt=receipt)
        code, report = self._run([xy])
        self.assertEqual(code, 1)
        self.assertIn("xy_series_source_missing", report["figures"][0]["issues"])

    def test_xy_receipt_must_match_source_extent(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            png(root / "p.png")
            (root / "points.csv").write_text("x,y\n0,10\n1,20\n", encoding="utf-8")
            receipt = {"mode": "series", "axes": {"x": {"label": "Distance", "units": "m"},
                       "y": {"label": "Pressure", "units": "Pa"}},
                       "series": [{"source": "points.csv", "label": "face values", "kind": "scatter",
                                   "point_count": 2, "x_data_limits": [0, 1], "y_data_limits": [10, 21]}]}
            figure = self._contour(kind="xy", variable="Pressure", selection="points.csv", receipt=receipt)
            (root / "outputs.json").write_text(json.dumps({"figures": [figure]}), encoding="utf-8")
            code, report = run_qc("figures", "--outputs", str(root / "outputs.json"))
        self.assertEqual(code, 1)
        self.assertIn("xy_source_unverifiable:points.csv", report["figures"][0]["issues"])

    def test_historical_figure_without_kind_is_not_retro_required(self) -> None:
        legacy = self._contour()
        legacy.pop("kind")
        code, report = self._run([legacy])
        self.assertEqual(code, 0, report)
        self.assertEqual(report["figures"][0]["kind"], "unspecified")

    def test_xy_custom_columns_histogram_spectrum_and_composite_animation_kinds(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            png(root / "p.png")
            (root / "profile.csv").write_text("arc_m,vel_ms\n0,1\n0.5,3\n1,2\n", encoding="utf-8")
            receipt_custom = {
                "mode": "series",
                "axes": {"x": {"label": "Arc", "units": "m"}, "y": {"label": "Velocity", "units": "m/s"}},
                "series": [{
                    "source": "profile.csv",
                    "label": "u",
                    "kind": "spectrum",
                    "x_col": "arc_m",
                    "y_col": "vel_ms",
                    "point_count": 3,
                    "x_data_limits": [0.0, 1.0],
                    "y_data_limits": [1.0, 3.0],
                }],
            }
            fig_xy = self._contour(kind="xy", variable="Velocity", units="m/s", selection="profile.csv", receipt=receipt_custom)
            receipt_hist = {
                "mode": "series",
                "axes": {"x": {"label": "Velocity"}, "y": {"label": "Count", "units": "1"}},
                "series": [{
                    "source": "profile.csv",
                    "label": "hist",
                    "kind": "histogram",
                    "y_col": "vel_ms",
                    "point_count": 3,
                    "y_data_limits": [1.0, 3.0],
                }],
            }
            fig_hist = self._contour(kind="xy", variable="Velocity", units="1", selection="profile.csv", receipt=receipt_hist)
            fig_comp = {
                "kind": "composite",
                "path": "p.png",
                "renderer": "Matplotlib Agg",
                "variable": "velocity",
                "selection": "z=1",
                "time_or_set": "steady",
                "location": "node",
                "view": "xy",
                "range": {"min": 0.0, "max": 3.0},
                "clipping": "none",
                "units": "m/s",
                "source_data": "p.png",
                "inspected": True,
                "inspection": {"method": "operator-visual", "by": "tester", "utc": "2026-01-01T00:00:00Z"},
                "receipt": {"bytes": 10},
            }
            fig_anim = {**fig_comp, "kind": "animation"}
            (root / "outputs.json").write_text(json.dumps({"figures": [fig_xy, fig_hist, fig_comp, fig_anim]}), encoding="utf-8")
            code, report = run_qc("figures", "--outputs", str(root / "outputs.json"))
        self.assertEqual(code, 0, report)


class DocxTests(unittest.TestCase):
    def _docx(self, root: Path, linked: bool) -> Path:
        image = root / "a.png"
        png(image)
        rel = "rLink1" if linked else "rId1"
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<w:body><wp:inline><wp:extent cx="914400" cy="457200"/>'
            f'<a:graphic><a:graphicData><pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:blipFill><a:blip r:{"link" if linked else "embed"}="{rel}"/></pic:blipFill></pic:pic></a:graphicData></a:graphic>'
            '</wp:inline></w:body></w:document>'
        )
        target = "https://example.com/a.png" if linked else "/media/a.png"
        rels = (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="{rel}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="{target}"/>'
            '</Relationships>'
        )
        path = root / "test.docx"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("word/document.xml", document)
            archive.writestr("word/_rels/document.xml.rels", rels)
            archive.writestr("media/a.png", image.read_bytes())
        return path

    def test_linked_image_is_not_silently_passed(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            code, report = run_qc("docx", "--file", str(self._docx(Path(raw), True)))
            self.assertEqual(code, 1)
            self.assertEqual(report["status"], "UNKNOWN")
            self.assertEqual(report["figures"][0]["status"], "UNKNOWN")
            self.assertIn("linked_image_not_verified", report["figures"][0]["issues"])

    def test_embedded_png_is_measured(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            code, report = run_qc("docx", "--file", str(self._docx(Path(raw), False)))
            self.assertEqual(code, 0)
            self.assertEqual(report["figures"][0]["effective_dpi_x"], 600.0)


if __name__ == "__main__":
    unittest.main()
