import tempfile
import unittest
from pathlib import Path

from pyfluent_mcp_compat.annotations import (
    COMPANION_TOOL_ANNOTATIONS,
    OFFICIAL_HINT_OVERRIDES,
)
from pyfluent_mcp_compat.server import CompatSolveMCP


class CompanionServerTests(unittest.TestCase):
    def test_server_replaces_compare_and_exposes_compatibility_report(self):
        server = CompatSolveMCP()
        names = server.__dict__["_domain_tool_names"]
        self.assertIn("compatibility_report", names)
        self.assertIn("compare_files", names)
        self.assertEqual(len(names), len(set(names)))

    def test_compat_inherits_official_011_public_extension_types(self):
        from ansys.fluent.mcp.common.base import FluentLeafMCP
        from ansys.fluent.mcp.common.errors import FluentMCPError
        from pyfluent_mcp_compat.operations import OperationInProgressError

        self.assertTrue(issubclass(CompatSolveMCP, FluentLeafMCP))
        self.assertTrue(issubclass(OperationInProgressError, FluentMCPError))


class ReportExportGuardTests(unittest.TestCase):
    def test_pdf_and_pptx_exports_refuse_existing_paths(self):
        from pyfluent_mcp_compat.server import refuse_existing_report_export

        with tempfile.TemporaryDirectory() as directory:
            existing = Path(directory) / "report.pdf"
            existing.write_bytes(b"already")
            refused = refuse_existing_report_export("export_pdf", str(existing))
            self.assertEqual(refused["error_code"], "output_exists")
            self.assertIsNone(refuse_existing_report_export("export_pptx", str(Path(directory) / "new.pptx")))
            html_dir = Path(directory) / "report-html"
            html_dir.mkdir()
            self.assertEqual(refuse_existing_report_export("export_html", str(html_dir))["error_code"], "output_exists")
            self.assertIsNone(refuse_existing_report_export("list", str(existing)))
            self.assertIsNone(refuse_existing_report_export("export_pdf", None))


class ErrorSchemaTests(unittest.IsolatedAsyncioTestCase):
    async def test_array_tools_allow_structured_error_payloads(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}

        for name in ("find_api", "find_named_object"):
            schema = tools[name].output_schema["properties"]["result"]
            self.assertIn("anyOf", schema)
            types = {branch.get("type") for branch in schema["anyOf"]}
            self.assertEqual(types, {"array", "object"})

    async def test_measurement_receipt_destination_is_optional_on_the_wire(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool.parameters for tool in await server.list_tools()}
        for name in ("compute_surface_integral", "compute_boundary_flux"):
            self.assertIn("receipt_run_dir", tools[name]["properties"])
            self.assertNotIn("receipt_run_dir", tools[name].get("required", []))


def _hints(annotations) -> dict:
    """Read the three MCP behavior hints from a ToolAnnotations model or a dict."""
    if isinstance(annotations, dict):
        return {
            "readOnlyHint": annotations.get("readOnlyHint"),
            "destructiveHint": annotations.get("destructiveHint"),
            "idempotentHint": annotations.get("idempotentHint"),
        }
    return {
        "readOnlyHint": annotations.read_only_hint,
        "destructiveHint": annotations.destructive_hint,
        "idempotentHint": annotations.idempotent_hint,
    }


class ToolAnnotationTests(unittest.IsolatedAsyncioTestCase):
    SIDE_EFFECT_TOOLS = (
        "compare_files",
        "compute_surface_integral",
        "compute_boundary_flux",
        "dpf_probe_results",
        "workbench_status",
        "render_xy_plot",
        "screenshot",
        "simulation_report",
    )
    FILE_WRITING_TOOLS = (
        "dpf_probe_results",
        "workbench_status",
        "render_xy_plot",
        "simulation_report",
    )

    async def test_every_companion_tool_declares_behavior_hints(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}
        for name in COMPANION_TOOL_ANNOTATIONS:
            hints = _hints(tools[name].annotations)
            self.assertIsNotNone(tools[name].annotations, name)
            self.assertEqual(
                set(hints), {"readOnlyHint", "destructiveHint", "idempotentHint"}, name
            )
            self.assertTrue(all(value is not None for value in hints.values()), name)

    async def test_side_effect_tools_are_not_advertised_as_read_only(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}
        for name in self.SIDE_EFFECT_TOOLS:
            self.assertFalse(_hints(tools[name].annotations)["readOnlyHint"], name)
        for name in ("compatibility_report", "compute_flux_balance", "audit_mesh_h5"):
            self.assertTrue(_hints(tools[name].annotations)["readOnlyHint"], name)

    async def test_tools_that_write_outputs_are_marked_destructive(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}
        for name in self.FILE_WRITING_TOOLS:
            self.assertTrue(_hints(tools[name].annotations)["destructiveHint"], name)
        for name in ("compare_files", "compute_surface_integral", "compute_boundary_flux", "screenshot"):
            self.assertFalse(_hints(tools[name].annotations)["destructiveHint"], name)

    async def test_registered_hints_match_the_companion_table(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}
        for name, hints in COMPANION_TOOL_ANNOTATIONS.items():
            self.assertEqual(_hints(tools[name].annotations), hints, name)

    async def test_official_annotation_map_is_never_modified(self):
        from ansys.fluent.mcp.common.host import annotations as official

        before = {
            name: dict(hints) for name, hints in official.LEAF_TOOL_ANNOTATIONS.items()
        }
        server = CompatSolveMCP()
        await server.list_tools()
        self.assertEqual(
            official.LEAF_TOOL_ANNOTATIONS,
            before,
            "the installed package annotation map must stay untouched",
        )
        self.assertTrue(official.annotations_for("compare_files")["readOnlyHint"])
        self.assertFalse(server.tool_annotations_for("compare_files")["readOnlyHint"])
        self.assertTrue(official.annotations_for("screenshot")["readOnlyHint"])
        self.assertFalse(server.tool_annotations_for("screenshot")["readOnlyHint"])
        self.assertFalse(server.tool_annotations_for("screenshot")["destructiveHint"])
        self.assertTrue(server.tool_annotations_for("screenshot")["idempotentHint"])
        official_report = official.annotations_for("simulation_report")
        self.assertTrue(official_report["idempotentHint"])
        self.assertFalse(official_report["destructiveHint"])
        report = server.tool_annotations_for("simulation_report")
        self.assertEqual(report, OFFICIAL_HINT_OVERRIDES["simulation_report"])
        self.assertFalse(report["readOnlyHint"])
        self.assertTrue(report["destructiveHint"])
        self.assertFalse(report["idempotentHint"])

    async def test_official_tools_keep_their_official_hints(self):
        server = CompatSolveMCP()
        self.assertEqual(
            server.tool_annotations_for("run_code")["destructiveHint"],
            True,
        )
        self.assertEqual(server.tool_annotations_for("session_status")["readOnlyHint"], True)
        self.assertIsNone(server.tool_annotations_for("not-a-tool"))


class SummarizeSetupEncodingTests(unittest.IsolatedAsyncioTestCase):
    def test_decode_fluent_report_bytes_handles_utf8_and_gbk(self):
        from pyfluent_mcp_compat.server import _decode_fluent_report_bytes

        text_u, enc_u = _decode_fluent_report_bytes("温度=300 K\n".encode("utf-8"))
        self.assertEqual(enc_u, "utf-8")
        self.assertEqual(text_u, "温度=300 K\n")

        text_g, enc_g = _decode_fluent_report_bytes("中文摘要: 300 K\n".encode("gbk"))
        self.assertEqual(enc_g, "gbk")
        self.assertEqual(text_g, "中文摘要: 300 K\n")
        self.assertNotIn("\ufffd", text_g)

    async def test_summarize_setup_decodes_gbk_and_preserves_expected_tool_set(self):
        import json
        import re
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        written_paths: list[Path] = []

        async def fake_run_code(code: str, **kwargs):
            del kwargs
            match = re.search(r"file_name=(['\"])(.+?)\1", code)
            self.assertIsNotNone(match, code)
            target = Path(match.group(2))
            written_paths.append(target)
            target.write_bytes("求解器摘要: 温度场 300 K\n".encode("gbk"))
            return SimpleNamespace(status="ok", stdout="", stderr="")

        backend = AsyncMock()
        backend.is_connected = lambda: True
        backend.run_code = AsyncMock(side_effect=fake_run_code)

        server = CompatSolveMCP(backends={"pyfluent": backend})
        tool_result = await server.call_tool("summarize_setup", {})
        payload = json.loads(tool_result.content[0].text)
        self.assertEqual(payload["encoding"], "gbk")
        self.assertIn("求解器摘要: 温度场 300 K", payload["summary"])
        self.assertNotIn("\ufffd", payload["summary"])
        self.assertTrue(written_paths and not written_paths[0].exists())

        expected_path = (
            Path(__file__).resolve().parents[2]
            / ".omp"
            / "runtime"
            / "pyfluent-profiles"
            / "v242-sp0"
            / "expected-tools.json"
        )
        expected = set(json.loads(expected_path.read_text(encoding="utf-8"))["tool_names"])
        actual = {tool.name for tool in await server.list_tools()}
        self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
