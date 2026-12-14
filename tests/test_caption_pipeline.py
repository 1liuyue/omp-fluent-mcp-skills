from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import caption_builder
import caption_qc
import mesh_inset_figure


class CaptionPipelineTest(unittest.TestCase):
    def test_mesh_inset_publication_mode_and_caption_roundtrip(self) -> None:
        polys = [
            np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]),
            np.array([[1.0, 0.0], [2.0, 0.0], [2.0, 1.0], [1.0, 1.0]]),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            rec = mesh_inset_figure.render_mesh_with_inset(
                polys,
                out_dir=out_dir,
                stem="pub-mesh-test",
                title="should_not_appear.cas.h5",
                preset="elsevier-1col",
                dpi=600,
                publication_mode=True,
                unit_style="paren",
                case_label="Stack baseline case",
                section_label="y = 30 m",
                total_cells=1800000,
            )
            self.assertTrue(rec["publication_mode"])
            manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            receipt = json.loads((out_dir / "render-receipt.json").read_text(encoding="utf-8"))
            meta = manifest["scenes"][0]["scene"]["caption_meta"]
            self.assertIsNone(meta["in_figure_suptitle"])
            self.assertEqual(meta["unit_style"], "paren")
            self.assertEqual([p["label"] for p in meta["panels"]], ["(a)", "(b)"])

            bundle = caption_builder.build_captions(manifest, receipt)
            qc = caption_qc.audit_captions(bundle, receipt)
            self.assertEqual(qc["status"], "EVIDENCE-COMPLETE", msg=json.dumps(qc, indent=2, ensure_ascii=False))
            self.assertEqual(qc["fail_count"], 0)
            self.assertEqual(qc["warn_count"], 0)
            self.assertIn("(a)", bundle["captions"][0]["caption_en"])
            self.assertIn("(b)", bundle["captions"][0]["caption_zh"])
            self.assertNotIn(".cas.h5", bundle["captions"][0]["caption_en"])

    def test_plot_runner_publication_mode_suppresses_title_and_sets_panel(self) -> None:
        worker = REPO_ROOT / "mcp-compat" / "src" / "pyfluent_mcp_compat" / "_workers" / "plot_runner.py"
        with tempfile.TemporaryDirectory() as tmp:
            out_png = Path(tmp) / "pub_xy.png"
            req = {
                "mode": "series",
                "title": "Internal raw title",
                "journal_preset": "elsevier-1col",
                "publication_mode": True,
                "panel_label": "(a)",
                "unit_style": "paren",
                "series": [
                    {"x": [0.0, 1.0, 2.0], "y": [1.0, 2.0, 3.0], "label": "60% load", "kind": "line", "source": "s1"},
                    {"x": [0.0, 1.0, 2.0], "y": [1.5, 2.6, 3.8], "label": "80% load", "kind": "line", "source": "s2"},
                ],
                "axes": {
                    "x": {"label": "r", "units": "m"},
                    "y": {"label": "v_y", "units": "m/s"},
                },
                "files": {"png": str(out_png)},
            }
            proc = subprocess.run(
                [sys.executable, str(worker)],
                input=json.dumps(req),
                text=True,
                capture_output=True,
                check=True,
            )
            marker = "@@OMP_MCP_RESULT@@"
            self.assertIn(marker, proc.stdout)
            payload = json.loads(proc.stdout.split(marker, 1)[1].strip())
            self.assertIsNone(payload.get("error"))
            self.assertTrue(payload["publication_mode"])
            self.assertEqual(payload["panel_label"], "(a)")
            self.assertEqual(payload["unit_style"], "paren")
            self.assertEqual(payload["suppressed_title"], "Internal raw title")
            self.assertAlmostEqual(payload["effective_dpi_x"], 600.0, places=0)
            self.assertTrue(out_png.is_file())

    def test_caption_builder_all_four_kinds_pass_qc(self) -> None:
        manifest = {
            "schema_version": 1,
            "renderer": "host-vtk-cff",
            "scenes": [
                {
                    "scene": {
                        "name": "s-contour-a",
                        "kind": "contour",
                        "dpi": 600,
                        "caption_meta": {
                            "kind": "contour",
                            "case_label": "Stack 80% load",
                            "variable": "static pressure",
                            "units": "Pa",
                            "pressure_reference": "gauge pressure",
                            "selection": "y = 30 m section",
                            "association": "cell-centered",
                            "time_set": "steady state",
                            "display_range": [-200.0, 400.0],
                            "comparison_group": "load-sweep-p",
                            "cmap": "viridis",
                            "unit_style": "bracket",
                            "renderer": "host-vtk-cff",
                        },
                    }
                },
                {
                    "scene": {
                        "name": "s-contour-b",
                        "kind": "contour",
                        "dpi": 600,
                        "caption_meta": {
                            "kind": "contour",
                            "case_label": "Stack 100% load",
                            "variable": "static pressure",
                            "units": "Pa",
                            "pressure_reference": "gauge pressure",
                            "selection": "y = 30 m section",
                            "association": "cell-centered",
                            "time_set": "steady state",
                            "display_range": [-200.0, 400.0],
                            "comparison_group": "load-sweep-p",
                            "cmap": "viridis",
                            "unit_style": "bracket",
                            "renderer": "host-vtk-cff",
                        },
                    }
                },
                {
                    "scene": {
                        "name": "s-stream",
                        "kind": "vector_streamline",
                        "dpi": 600,
                        "caption_meta": {
                            "kind": "vector_streamline",
                            "case_label": "Stack baseline",
                            "variable": "velocity magnitude",
                            "units": "m/s",
                            "selection": "interior stack volume",
                            "time_set": "steady state",
                            "unit_style": "bracket",
                            "renderer": "host-vtk-cff",
                        },
                    }
                },
                {
                    "scene": {
                        "name": "s-gci",
                        "kind": "xy",
                        "dpi": 600,
                        "caption_meta": {
                            "kind": "xy",
                            "case_label": "Stack grid convergence",
                            "x_label": "h",
                            "x_units": "m",
                            "y_label": "pressure drop",
                            "y_units": "Pa (gauge)",
                            "series_sources": ["coarse", "medium", "fine"],
                            "gci_summary": {
                                "r21": 1.50,
                                "r32": 1.33,
                                "observed_order_p": 1.53,
                                "gci_fine_21_pct": 2.17,
                                "fs": 1.25,
                            },
                            "unit_style": "bracket",
                            "renderer": "host-matplotlib",
                        },
                    }
                },
            ],
        }
        receipt = {
            "receipts": [
                {"scene": "s-contour-a", "renderer": "host-vtk-cff", "effective_dpi_x": 600.0},
                {"scene": "s-contour-b", "renderer": "host-vtk-cff", "effective_dpi_x": 600.0},
                {"scene": "s-stream", "renderer": "host-vtk-cff", "effective_dpi_x": 600.0},
                {"scene": "s-gci", "renderer": "host-matplotlib", "effective_dpi_x": 600.0},
            ]
        }
        bundle = caption_builder.build_captions(manifest, receipt)
        md = caption_builder.render_captions_markdown(bundle)
        self.assertIn("Fig. 1.", md)
        self.assertIn("GCI21 = 2.17%", md)
        qc = caption_qc.audit_captions(bundle, receipt)
        self.assertEqual(qc["status"], "EVIDENCE-COMPLETE", msg=json.dumps(qc, indent=2, ensure_ascii=False))

    def test_caption_qc_catches_all_seven_rules(self) -> None:
        bad_bundle = {
            "captions": [
                {
                    "scene": "bad-1",
                    "renderer": "host-matplotlib",
                    "unit_style": "bracket",
                    "comparison_group": "grpA",
                    "display_range": [0.0, 10.0],
                    "panels": ["(a)", "(b)"],
                    "in_figure_suptitle": "stack(180w+80%).cas.h5",
                    "caption_en": "Fig. 1. Static pressure distribution for (a) only; solver-native screenshot shows perfect agreement.",
                    "caption_zh": "图 1 稳态流线的瞬态迹线分布，高度一致。",
                },
                {
                    "scene": "bad-2",
                    "renderer": "host-matplotlib",
                    "unit_style": "paren",
                    "comparison_group": "grpA",
                    "display_range": [0.0, 20.0],
                    "panels": [],
                    "caption_en": "Fig. 2. Velocity plot without units.",
                    "caption_zh": "图 2 无单位速度图。",
                },
            ]
        }
        receipt = {
            "receipts": [
                {"scene": "bad-1", "renderer": "host-vtk-cff"},
                {"scene": "bad-2", "renderer": "host-matplotlib"},
            ]
        }
        qc = caption_qc.audit_captions(bad_bundle, receipt)
        self.assertEqual(qc["status"], "FAIL")
        fail_rules = {f["rule"] for f in qc["failures"]}
        warn_rules = {w["rule"] for w in qc["warnings"]}
        for expected_rule in ("QC-1", "QC-2", "QC-3", "QC-4", "QC-5", "QC-6"):
            self.assertIn(expected_rule, fail_rules, msg=f"Missing {expected_rule} in {qc}")
        self.assertIn("QC-7", warn_rules)

    def test_caption_qc_enforces_metadata_publication_and_unit_style(self) -> None:
        complete = {
            "kind": "contour",
            "case_label": "case80",
            "variable": "velocity_magnitude",
            "units": "m/s",
            "selection": "plane",
            "association": "cell",
            "time_set": "steady",
            "display_range": [0.0, 10.0],
            "cmap": "viridis",
            "renderer": "host-matplotlib",
            "dpi": 600,
        }
        bundle = {
            "captions": [
                {
                    "scene": "missing-meta",
                    "kind": "contour",
                    "caption_meta": {"kind": "contour"},
                    "caption_en": "Velocity [m/s]",
                    "caption_zh": "速度 [m/s]",
                },
                {
                    "scene": "publication-title",
                    "kind": "contour",
                    "publication_mode": True,
                    "in_figure_suptitle": "Forbidden title",
                    "caption_meta": complete,
                    "caption_en": "Velocity (m/s)",
                    "caption_zh": "速度 (m/s)",
                },
            ]
        }
        qc = caption_qc.audit_captions(bundle)
        rules = {failure["rule"] for failure in qc["failures"]}
        self.assertIn("QC-8", rules)
        self.assertIn("QC-9", rules)
        self.assertIn("QC-3", rules)

    def test_mcp_adapter_render_xy_plot_publication_passthrough(self) -> None:
        from unittest import mock

        mcp_src = str(REPO_ROOT / "mcp-compat" / "src")
        if mcp_src not in sys.path:
            sys.path.insert(0, mcp_src)
        from pyfluent_mcp_compat import adapter_plot
        from pyfluent_mcp_compat._workers.plot_runner import run_plot_job

        def _inproc_child(*, params, **kwargs):
            return run_plot_job(params), None, sys.executable

        def _run_sync(coro):
            try:
                coro.send(None)
            except StopIteration as stop:
                return stop.value
            raise AssertionError("render_xy_plot_tool unexpectedly suspended")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            adapter_plot, "run_child_module_file", side_effect=_inproc_child
        ):
            out_png = str(Path(tmp) / "adapter_pub.png")
            res = _run_sync(
                adapter_plot.render_xy_plot_tool(
                    None,
                    out_png=out_png,
                    title="Suppressed raw title",
                    xlabel="r",
                    ylabel="v_y",
                    x_units="m",
                    y_units="m/s",
                    series=[
                        {"x": [0.0, 1.0, 2.0], "y": [10.0, 14.0, 12.0], "label": "80% load", "kind": "line", "source": "bench"}
                    ],
                    formats=["png"],
                    journal_preset="elsevier-1col",
                    publication_mode=True,
                    panel_label="(a)",
                    unit_style="paren",
                )
            )
            self.assertEqual(res.get("status"), "ok", msg=res)
            self.assertEqual(res.get("journal_preset"), "elsevier-1col")
            self.assertAlmostEqual(res.get("effective_dpi_x"), 600.0, places=0)
            self.assertTrue(res.get("publication_mode"))
            self.assertEqual(res.get("panel_label"), "(a)")
            self.assertEqual(res.get("unit_style"), "paren")
            self.assertEqual(res.get("suppressed_title"), "Suppressed raw title")


if __name__ == "__main__":
    unittest.main()
