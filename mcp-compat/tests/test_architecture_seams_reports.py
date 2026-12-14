"""Architecture seams for the live solver report tools (M14-M15).

M14: ``tool_flux`` imports no private symbol from ``tool_surface``.
M15: both report tools are thin adapters over ``_report_executor`` and keep
identical missing-row, busy-solver and inactive-domain behaviour.
"""
from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyfluent_mcp_compat import _report_executor
from pyfluent_mcp_compat.operations import OperationInProgressError
from pyfluent_mcp_compat.tool_flux import boundary_flux_tool
from pyfluent_mcp_compat.tool_surface import surface_integral_tool

SRC = Path(__file__).resolve().parents[1] / "src" / "pyfluent_mcp_compat"

FLUX_REPORT = """Mass Flow Rate                                       [kg/s]
------------------------------------------------------------------
                           inlet                         10.0
                          outlet                         -9.0
                             Net                          1.0
"""


def _surface_arguments(*, domain_active=True):
    return {
        "surface_names": {
            "is_active": True,
            "allowed_values": ["inlet", "outlet"],
        },
        "current_domain": (
            {"allowed_values": ["mixture"]}
            if domain_active
            else {"is_active": False}
        ),
    }


def _flux_arguments(*, domain_active=True):
    return {
        "zones": {"is_active": True, "allowed_values": ["inlet", "outlet"]},
        "domain": (
            {"allowed_values": ["mixture"]}
            if domain_active
            else {"is_active": False}
        ),
    }


def _validation():
    return SimpleNamespace(status="ok", error_code=None, message=None, warnings=[])


def _backend(arguments, *, stdout=FLUX_REPORT):
    backend = AsyncMock()
    backend.get_command_arguments = AsyncMock(
        return_value={"arguments": arguments}
    )
    backend.get_active_status = AsyncMock(
        side_effect=lambda paths: {"results": {path: True for path in paths}}
    )
    backend.validate_code = AsyncMock(return_value=_validation())
    backend.run_code = AsyncMock(
        return_value=SimpleNamespace(
            status="ok", stdout=stdout, stderr="", error_code=None
        )
    )
    return backend


class ToolFluxImportSeamTests(unittest.TestCase):
    def test_M14_tool_flux_has_no_private_tool_surface_import(self):
        source = (SRC / "tool_flux.py").read_text(encoding="utf-8")
        self.assertNotIn("from .tool_surface import _", source)
        tree = ast.parse(source)
        imported = [
            (node.module, alias.name)
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == ".tool_surface"
            for alias in node.names
        ]
        self.assertEqual(imported, [])

    def test_M14_tool_flux_uses_the_shared_report_executor(self):
        source = (SRC / "tool_flux.py").read_text(encoding="utf-8")
        self.assertIn("from . import _report_executor", source)
        self.assertIn("_report_executor.execute_solver_report(", source)


class ReportExecutorRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_M15_surface_integral_tool_routes_through_the_executor(self):
        executor = AsyncMock(return_value={"status": "ok"})
        with patch.object(_report_executor, "execute_solver_report", executor):
            out = await surface_integral_tool(
                _backend(_surface_arguments()),
                operation="mass_flow_rate",
                field="mass_flow_rate",
                surfaces=["inlet"],
                receipt_run_dir=None,
            )
        self.assertEqual(out, {"status": "ok"})
        command = executor.await_args.kwargs["command"]
        self.assertIsInstance(command, _report_executor.ReportCommand)
        self.assertEqual(
            command.path, "results/report/surface_integrals/mass_flow_rate"
        )
        self.assertEqual(command.noun, "surface")
        self.assertEqual(
            executor.await_args.kwargs["receipt_tool"], "compute_surface_integral"
        )

    async def test_M15_boundary_flux_tool_routes_through_the_executor(self):
        executor = AsyncMock(return_value={"status": "ok"})
        with patch.object(_report_executor, "execute_solver_report", executor):
            out = await boundary_flux_tool(
                _backend(_flux_arguments()), zones=["inlet"]
            )
        self.assertEqual(out, {"status": "ok"})
        command = executor.await_args.kwargs["command"]
        self.assertEqual(command.path, "results/report/fluxes/mass_flow")
        self.assertEqual(command.noun, "zone")
        self.assertEqual(
            executor.await_args.kwargs["receipt_tool"], "compute_boundary_flux"
        )

    async def test_M15_missing_row_proof_is_identical_for_both_tools(self):
        partial = (
            "Mass Flow Rate                                       [kg/s]\n"
            "------------------------------------------------------------------\n"
            "                          outlet                         -9.0\n"
        )
        surface = await surface_integral_tool(
            _backend(_surface_arguments(), stdout=partial),
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["inlet"],
        )
        flux = await boundary_flux_tool(
            _backend(_flux_arguments(), stdout=partial), zones=["inlet"]
        )
        for out in (surface, flux):
            self.assertEqual(out["status"], "error")
            self.assertEqual(out["error_code"], "result_incomplete")
            self.assertEqual(out["evidence"], "solver-report-missing-row")
        self.assertEqual(surface["reported_surfaces"], ["outlet"])
        self.assertEqual(flux["reported_zones"], ["outlet"])
        self.assertEqual(surface["missing_surfaces"], ["inlet"])
        self.assertEqual(flux["missing_zones"], ["inlet"])

    async def test_M15_busy_solver_is_reported_identically(self):
        busy = AsyncMock(
            side_effect=OperationInProgressError("run_code is still running")
        )
        backend = _backend(_surface_arguments())
        backend.get_command_arguments = busy
        surface = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["inlet"],
        )
        backend = _backend(_flux_arguments())
        backend.get_command_arguments = busy
        flux = await boundary_flux_tool(backend, zones=["inlet"])
        for out in (surface, flux):
            self.assertEqual(out["error_code"], "operation_in_progress")
            self.assertIn("do not retry", out["next_step"])
            self.assertNotIn("retry once", out["next_step"])

    async def test_M15_inactive_domain_is_omitted_identically(self):
        surface_backend = _backend(_surface_arguments(domain_active=False))
        surface = await surface_integral_tool(
            surface_backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["inlet"],
        )
        flux_backend = _backend(_flux_arguments(domain_active=False))
        flux = await boundary_flux_tool(flux_backend, zones=["inlet"])
        for out in (surface, flux):
            self.assertEqual(out["status"], "ok")
            self.assertIsNone(out["domain"])
            self.assertFalse(out["domain_discovery"]["active"])
        self.assertNotIn("current_domain=", surface_backend.run_code.await_args.args[0])
        self.assertNotIn("domain=", flux_backend.run_code.await_args.args[0])

    async def test_M15_both_tools_persist_their_receipt_through_one_store(self):
        with tempfile.TemporaryDirectory() as run_dir:
            (Path(run_dir) / "run.json").write_text("{}", encoding="utf-8")
            surface = await surface_integral_tool(
                _backend(_surface_arguments()),
                operation="mass_flow_rate",
                field="mass_flow_rate",
                surfaces=["inlet"],
                receipt_run_dir=run_dir,
            )
            flux = await boundary_flux_tool(
                _backend(_flux_arguments()),
                zones=["inlet"],
                receipt_run_dir=run_dir,
            )
            receipts = sorted(
                path.name for path in (Path(run_dir) / "receipts").iterdir()
            )
        self.assertEqual(surface["status"], "ok")
        self.assertEqual(flux["status"], "ok")
        self.assertTrue(surface["receipt"].startswith("receipts/"))
        self.assertTrue(flux["receipt"].startswith("receipts/"))
        self.assertEqual(len(receipts), 2)


if __name__ == "__main__":
    unittest.main()
