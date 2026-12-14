from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

MCP_COMPAT_SRC = Path(__file__).resolve().parents[1] / "src"
if str(MCP_COMPAT_SRC) not in sys.path:
    sys.path.insert(0, str(MCP_COMPAT_SRC))

from pyfluent_mcp_compat.metrics_bus import (  # noqa: E402
    build_metrics_bundle,
    collect_live_flux_metrics,
    from_boundary_flux_receipt,
    normalize_report_definition_result,
    parse_flux_report_file,
)
from pyfluent_mcp_compat.tool_flux import boundary_flux_tool  # noqa: E402


SAMPLE_REPORT = """               Mass Flow Rate                                [kg/s]
-----------------------------------------------------------------
               inlet                                   0.05000000
              outlet                                  -0.05000100
-----------------------------------------------------------------
                 Net                                  -0.00000100
"""


class MetricsBusUnitTests(unittest.TestCase):
    def test_parse_flux_report_file_handles_utf8_and_gbk(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            utf8_file = root / "flux_utf8.txt"
            utf8_file.write_text(SAMPLE_REPORT, encoding="utf-8")
            parsed = parse_flux_report_file(utf8_file)
            self.assertTrue(parsed["finite_ok"])
            self.assertEqual(parsed["source_channel"], "flux_file")
            self.assertEqual(parsed["precision"], "double")
            self.assertAlmostEqual(parsed["reported_net"], -1e-6, places=10)
            self.assertAlmostEqual(parsed["recomputed_net"], -1e-6, places=10)

            gbk_file = root / "flux_gbk.txt"
            gbk_file.write_bytes(("质量流量报告\n" + SAMPLE_REPORT).encode("gbk"))
            parsed_gbk = parse_flux_report_file(gbk_file)
            self.assertEqual(parsed_gbk["encoding_used"], "gbk")
            self.assertTrue(parsed_gbk["finite_ok"])

    def test_parse_flux_report_file_rejects_non_finite_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "nan_flux.txt"
            fp.write_text(
                "Mass Flow Rate [kg/s]\n---\n  inlet   1.0\n  outlet  nan\n  Net     nan\n",
                encoding="utf-8",
            )
            entry = parse_flux_report_file(fp)
            self.assertFalse(entry["finite_ok"])
            bundle = build_metrics_bundle([entry])
            self.assertFalse(bundle["finite_ok"])
            self.assertEqual(bundle["non_finite_metrics"], ["mass_flow"])

    def test_normalize_report_definition_and_receipt_conversion(self):
        raw = [{"mass_def": {"inlet": [0.05], "outlet": [-0.050001]}}]
        norm = normalize_report_definition_result(
            raw, metric_name="mass_def", units="kg/s", zones=["inlet", "outlet"]
        )
        self.assertTrue(norm["finite_ok"])
        self.assertEqual(norm["source_channel"], "report_definition")
        self.assertEqual(len(norm["surfaces"]), 2)
        self.assertAlmostEqual(norm["recomputed_net"], -1e-6, places=10)

        receipt = {
            "status": "ok",
            "source_channel": "flux_stdout",
            "precision": "double",
            "stdout_sha256": "abc123",
            "record": {
                "units": "kg/s",
                "domain": None,
                "surfaces": [{"name": "inlet", "value": 0.05}, {"name": "outlet", "value": -0.05}],
                "reported_net": 0.0,
            },
        }
        entry = from_boundary_flux_receipt(receipt)
        self.assertTrue(entry["finite_ok"])
        self.assertEqual(entry["source_channel"], "flux_stdout")
        self.assertEqual(entry["reported_net"], 0.0)

    def test_collect_live_flux_metrics_omits_inactive_domain_and_cleans_temp_def(self):
        calls: list[dict] = []

        class FakeFluxCmd:
            domain = SimpleNamespace(is_active=lambda: False)

            def __call__(self, **kwargs):
                calls.append(dict(kwargs))
                Path(kwargs["file_name"]).write_text(SAMPLE_REPORT, encoding="utf-8")

        class FakeReportDefs:
            def __init__(self):
                self.flux: dict[str, dict] = {}

            def compute(self, *, report_defs):
                name = report_defs[0]
                return {name: {"inlet": 0.05, "outlet": -0.050001}}

        report_defs = FakeReportDefs()
        solver = SimpleNamespace(
            settings=SimpleNamespace(
                results=SimpleNamespace(report=SimpleNamespace(fluxes=SimpleNamespace(mass_flow=FakeFluxCmd()))),
                solution=SimpleNamespace(report_definitions=report_defs),
            )
        )
        bundle = collect_live_flux_metrics(solver, ["inlet", "outlet"], domain="mixture")
        self.assertTrue(bundle["finite_ok"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("domain", calls[0])
        self.assertNotIn("physics", calls[0])
        self.assertTrue(calls[0]["write_to_file"])
        self.assertEqual(report_defs.flux, {})
        self.assertEqual(bundle["cross_check"]["matched_zones"], 2)
        self.assertAlmostEqual(bundle["cross_check"]["max_abs_diff"], 0.0, places=12)


class PreferFileFluxToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_boundary_flux_tool_prefer_file_writes_reads_and_cleans_up(self):
        captured_code: list[str] = []
        seen_paths: list[Path] = []

        async def fake_run_code(code: str):
            captured_code.append(code)
            marker = "file_name="
            raw_path = code.split(marker, 1)[1].rstrip(")").strip()
            fp = Path(eval(raw_path))  # noqa: S307 - literal path generated by tool_flux
            seen_paths.append(fp)
            fp.write_text(SAMPLE_REPORT, encoding="utf-8")
            return SimpleNamespace(status="ok", stdout="", stderr="", error_code=None)

        backend = AsyncMock()
        backend.get_command_arguments.return_value = {
            "arguments": {
                "zones": {"is_active": True, "allowed_values": ["inlet", "outlet"]},
                "domain": {"is_active": False},
            }
        }
        backend.get_active_status.return_value = {"results": {"results/report/fluxes/mass_flow": True}}
        backend.validate_code.return_value = SimpleNamespace(status="ok", warnings=[])
        backend.run_code.side_effect = fake_run_code

        with tempfile.TemporaryDirectory() as run_dir:
            (Path(run_dir) / ".evidence").mkdir()
            (Path(run_dir) / ".evidence" / "run.json").write_text("{}", encoding="utf-8")
            res = await boundary_flux_tool(
                backend,
                zones=["inlet", "outlet"],
                receipt_run_dir=run_dir,
                prefer_file=True,
            )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source_channel"], "flux_file")
        self.assertEqual(res["precision"], "double")
        self.assertTrue(res["write_to_file"])
        self.assertIn("file_sha256", res)
        self.assertIn("write_to_file=True", captured_code[0])
        self.assertNotIn("domain=", captured_code[0])
        self.assertEqual(len(seen_paths), 1)
        self.assertFalse(seen_paths[0].exists())


if __name__ == "__main__":
    unittest.main()
