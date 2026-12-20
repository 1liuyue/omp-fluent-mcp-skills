from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pyfluent_mcp_compat._adapter_base import (
    RESULT_MARKER,
    ScriptRun,
    VIZ_WORKER_ENV,
)
from pyfluent_mcp_compat.adapter_viz import render_case_figure_tool

_RUN = "pyfluent_mcp_compat._adapter_base.run_script"


def _child(payload: dict, returncode: int = 0) -> ScriptRun:
    return ScriptRun(
        returncode=returncode,
        stdout=RESULT_MARKER + json.dumps(payload),
        stderr="",
        timed_out=False,
    )


class FigureToolArgumentTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_case_is_rejected_before_any_work(self):
        with tempfile.TemporaryDirectory() as directory:
            result = await render_case_figure_tool(
                None,
                case=str(Path(directory) / "missing.cas.h5"),
                data=str(Path(directory) / "missing.dat.h5"),
                scene={"name": "p", "kind": "contour", "surfaces": ["wall"], "field": "SV_P"},
                out_dir=directory,
            )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "invalid_arguments")
        self.assertEqual(result["argument"], "case")

    async def test_duplicate_scene_names_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory) / "a.cas.h5"
            data = Path(directory) / "a.dat.h5"
            case.write_bytes(b"x")
            data.write_bytes(b"x")
            result = await render_case_figure_tool(
                None,
                case=str(case),
                data=str(data),
                scene=[
                    {"name": "same", "kind": "mesh", "surfaces": ["wall"]},
                    {"name": "same", "kind": "mesh", "surfaces": ["inlet"]},
                ],
                out_dir=directory,
            )
        self.assertEqual(result["error_code"], "invalid_arguments")
        self.assertIn("unique", result["message"])

    async def test_unsupported_format_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory) / "a.cas.h5"
            data = Path(directory) / "a.dat.h5"
            case.write_bytes(b"x")
            data.write_bytes(b"x")
            result = await render_case_figure_tool(
                None,
                case=str(case),
                data=str(data),
                scene={"name": "m", "kind": "mesh", "surfaces": ["wall"]},
                out_dir=directory,
                formats="png,jpeg",
            )
        self.assertEqual(result["error_code"], "invalid_arguments")
        self.assertEqual(result["argument"], "formats")

    async def test_missing_worker_is_reported_not_guessed(self):
        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory) / "a.cas.h5"
            data = Path(directory) / "a.dat.h5"
            case.write_bytes(b"x")
            data.write_bytes(b"x")
            with patch.dict(os.environ, {VIZ_WORKER_ENV: str(Path(directory) / "nope.py")}):
                result = await render_case_figure_tool(
                    None,
                    case=str(case),
                    data=str(data),
                    scene={"name": "m", "kind": "mesh", "surfaces": ["wall"]},
                    out_dir=directory,
                )
        self.assertEqual(result["error_code"], "worker_missing")


class FigureToolExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def _args(self, directory: str) -> dict:
        case = Path(directory) / "a.cas.h5"
        data = Path(directory) / "a.dat.h5"
        worker = Path(directory) / "worker.py"
        case.write_bytes(b"x")
        data.write_bytes(b"x")
        worker.write_text("# stub\n", encoding="utf-8")
        return {
            "case": str(case),
            "data": str(data),
            "scene": {"name": "p", "kind": "contour", "surfaces": ["wall"], "field": "SV_P"},
            "out_dir": directory,
            "_worker": worker,
        }

    async def test_success_reports_the_receipt_and_checks_the_files(self):
        with tempfile.TemporaryDirectory() as directory:
            args = await self._args(directory)
            png = Path(directory) / "p.png"
            png.write_bytes(b"image")
            payload = {
                "ok": True,
                "manifest": str(Path(directory) / "manifest.json"),
                "receipt": {
                    "renderer": "PyVista 0.46.5 / VTK offscreen",
                    "receipts": [
                        {
                            "scene": "p",
                            "files": [str(png)],
                            "surfaces": ["wall"],
                            "range": [0.0, 1.0],
                            "bytes": 5,
                        }
                    ],
                },
                "logs": {"extract_rc": 0, "render_rc": 0},
            }
            with patch.dict(os.environ, {VIZ_WORKER_ENV: str(args.pop("_worker"))}), patch(
                _RUN, return_value=_child(payload)
            ):
                result = await render_case_figure_tool(None, **args)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["tool"], "render_case_figure")
        self.assertEqual(result["scene_count"], 1)
        self.assertEqual(result["renderer"], "PyVista 0.46.5 / VTK offscreen")

    async def test_a_receipt_for_a_missing_file_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            args = await self._args(directory)
            payload = {
                "ok": True,
                "manifest": str(Path(directory) / "manifest.json"),
                "receipt": {
                    "renderer": "PyVista",
                    "receipts": [{"scene": "p", "files": [str(Path(directory) / "gone.png")]}],
                },
            }
            with patch.dict(os.environ, {VIZ_WORKER_ENV: str(args.pop("_worker"))}), patch(
                _RUN, return_value=_child(payload)
            ):
                result = await render_case_figure_tool(None, **args)
        self.assertEqual(result["error_code"], "output_missing")
        self.assertIn("gone.png", " ".join(result["missing"]))

    async def test_child_error_is_mapped_not_swallowed(self):
        with tempfile.TemporaryDirectory() as directory:
            args = await self._args(directory)
            payload = {
                "error": {
                    "code": "invalid_arguments",
                    "message": "scene 'p': unknown surfaces ['nope']",
                }
            }
            with patch.dict(os.environ, {VIZ_WORKER_ENV: str(args.pop("_worker"))}), patch(
                _RUN, return_value=_child(payload)
            ):
                result = await render_case_figure_tool(None, **args)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "invalid_arguments")
        self.assertIn("unknown surfaces", result["message"])


class FigureToolSharedRangeAndRerenderTest(unittest.IsolatedAsyncioTestCase):
    def test_resolve_manifest_ranges_shares_same_field_across_scenes(self):
        from pyfluent_mcp_compat.adapter_viz import resolve_manifest_ranges

        manifest = {
            "scenes": [
                {
                    "scene": {"name": "a", "kind": "contour", "field": "velocity", "range": "shared"},
                    "surfaces": [{"surface": "s1", "min": 1.0, "max": 10.0}],
                },
                {
                    "scene": {"name": "b", "kind": "contour", "field": "velocity", "range": "shared"},
                    "surfaces": [{"surface": "s2", "min": -2.0, "max": 8.0}],
                },
                {
                    "scene": {"name": "c", "kind": "contour", "field": "pressure", "range": [0, 5]},
                    "surfaces": [{"surface": "s3", "min": -1.0, "max": 9.0}],
                },
            ]
        }
        resolved = resolve_manifest_ranges(manifest)
        self.assertEqual(resolved["scenes"][0]["range"], [-2.0, 10.0])
        self.assertEqual(resolved["scenes"][0]["range_source"], "shared")
        self.assertEqual(resolved["scenes"][1]["range"], [-2.0, 10.0])
        self.assertEqual(resolved["scenes"][2]["range"], [0.0, 5.0])
        self.assertEqual(resolved["scenes"][2]["range_source"], "explicit")

    async def test_invalid_range_is_rejected_before_running_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory) / "a.cas.h5"
            data = Path(directory) / "a.dat.h5"
            case.write_bytes(b"x")
            data.write_bytes(b"x")
            result = await render_case_figure_tool(
                None,
                case=str(case),
                data=str(data),
                scene={"name": "p", "kind": "contour", "surfaces": ["wall"], "field": "p", "range": [5.0, 1.0]},
                out_dir=directory,
            )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "invalid_arguments")

    async def test_rerender_rejects_extraction_field_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            npz = base / "p_wall.npz"
            npz.write_bytes(b"stub")
            manifest_path = base / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "scenes": [
                            {
                                "scene": {"name": "p", "kind": "contour", "surfaces": ["wall"], "field": "SV_P"},
                                "surfaces": [{"surface": "wall", "npz": "p_wall.npz", "min": 0.0, "max": 1.0}],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            worker = base / "worker.py"
            worker.write_text("# stub\n", encoding="utf-8")
            with patch.dict(os.environ, {VIZ_WORKER_ENV: str(worker)}):
                result = await render_case_figure_tool(
                    None,
                    manifest=str(manifest_path),
                    scene={"name": "p", "kind": "contour", "surfaces": ["wall"], "field": "SV_T"},
                    out_dir=str(base / "rerender"),
                )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "rerender_requires_extract")

    async def test_rerender_only_merges_view_and_range_without_extract(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            npz = base / "p_wall.npz"
            npz.write_bytes(b"stub")
            manifest_path = base / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "scenes": [
                            {
                                "scene": {"name": "p", "kind": "contour", "surfaces": ["wall"], "field": "SV_P"},
                                "surfaces": [{"surface": "wall", "npz": "p_wall.npz", "min": 0.0, "max": 10.0}],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            worker = base / "worker.py"
            worker.write_text("# stub\n", encoding="utf-8")
            out_dir = base / "rerender"
            out_dir.mkdir()
            png = out_dir / "p.png"
            png.write_bytes(b"pngdata")
            payload = {
                "ok": True,
                "manifest": str(out_dir / "manifest.json"),
                "rerender_only": True,
                "receipt": {
                    "renderer": "PyVista",
                    "receipts": [{"scene": "p", "files": [str(png)], "range": [1.0, 9.0]}],
                },
                "logs": {"extract_rc": None, "rerender_only": True, "render_rc": 0},
            }
            with patch.dict(os.environ, {VIZ_WORKER_ENV: str(worker)}), patch(
                _RUN, return_value=_child(payload)
            ):
                result = await render_case_figure_tool(
                    None,
                    manifest=str(manifest_path),
                    scene={"name": "p", "view": "xy", "zoom": 1.3, "range": [1.0, 9.0]},
                    out_dir=str(out_dir),
                )
            self.assertEqual(result["status"], "ok", result)
            self.assertTrue(result["rerender_only"])
            merged = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(merged["scenes"][0]["scene"]["view"], "xy")
            self.assertEqual(merged["scenes"][0]["range"], [1.0, 9.0])
            self.assertEqual(merged["scenes"][0]["range_source"], "explicit")
            self.assertEqual(merged["scenes"][0]["surfaces"][0]["npz"], str(npz.resolve()))


if __name__ == "__main__":
    unittest.main()
