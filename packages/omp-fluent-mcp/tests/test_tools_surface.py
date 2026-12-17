import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import sys

from pyfluent_mcp_compat._adapter_base import RESULT_MARKER, ScriptRun
from pyfluent_mcp_compat.adapter_plot import render_xy_plot_tool
from pyfluent_mcp_compat.server import CompatSolveMCP

from pyfluent_mcp_compat.operations import OperationInProgressError
from pyfluent_mcp_compat.tool_registry import COMPAT_ROUTE
from pyfluent_mcp_compat.tools import (
    boundary_flux_tool,
    compatibility_report_tool,
    companion_domain_tools,
    flux_balance_tool,
    surface_integral_tool,
    _generated_root,
)

ARGS_OK = {
    "argument_names": ["surface_names", "report_of"],
    "arguments": {
        "surface_names": {
            "type_hint": "StringList",
            "is_active": True,
            "allowed_values": ["outlet", "cold-inlet", "hot-inlet"],
        },
        "report_of": {"type_hint": "String", "is_active": False},
    },
}

MASS_REPORT = """Mass Flow Rate                                       [kg/s]
------------------------------------------------------------------
                          outlet                        -10.0
                       cold-inlet                          5.0
                        hot-inlet                          5.0
                                Net                      0.0
"""


def _args_with_allowed(names):
    return {
        "argument_names": ["surface_names"],
        "arguments": {
            "surface_names": {"type_hint": "StringList", "is_active": True, "allowed_values": list(names)}
        },
    }


def _validation(status="ok", error_code=None, message=None):
    return SimpleNamespace(status=status, error_code=error_code, message=message, warnings=[])


def _backend(args, active=True, validation=None, stdout=MASS_REPORT):
    b = AsyncMock()
    b.get_command_arguments = AsyncMock(return_value=args)
    b.get_active_status = AsyncMock(return_value={"results": {"results/report/surface_integrals/mass_flow_rate": active}})
    b.validate_code = AsyncMock(return_value=validation or _validation())
    b.run_code = AsyncMock(
        return_value=SimpleNamespace(status="ok", stdout=stdout, stderr="", error_code=None)
    )
    return b


class SurfaceToolPreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_surface_is_rejected_before_solver_execution(self):
        b = _backend(ARGS_OK)
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate", surfaces=["inlet"], domain="mixture"
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "unknown_surface")
        self.assertIn("cold-inlet", out["allowed_values"])
        b.run_code.assert_not_awaited()

    async def test_inactive_command_reports_the_real_cause(self):
        args = {
            "argument_names": ["surface_names"],
            "arguments": {"surface_names": {"type_hint": "StringList", "is_active": True}},
        }
        b = _backend(args, active=False)
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate", surfaces=["outlet"], domain="mixture"
        )
        self.assertEqual(out["error_code"], "inactive_path")
        self.assertIn("data", out["message"].lower())
        b.run_code.assert_not_awaited()

    async def test_active_status_probe_failure_is_structured_and_stops_execution(self):
        b = _backend(ARGS_OK)
        b.get_active_status.side_effect = RuntimeError("probe unavailable")
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate", surfaces=["outlet"], domain="mixture"
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "path_probe_failed")
        b.run_code.assert_not_awaited()

    async def test_validate_rejection_stops_before_solver_execution(self):
        b = _backend(ARGS_OK, validation=_validation(
            status="error", error_code="unknown_settings_path", message="bad path"
        ))
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate", surfaces=["outlet"], domain="mixture"
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "validation_failed")
        self.assertEqual(out["validation_error_code"], "unknown_settings_path")
        self.assertIn("validate_code passes", out["next_step"])
        b.run_code.assert_not_awaited()

    async def test_validate_exception_stops_before_solver_execution(self):
        b = _backend(ARGS_OK)
        b.validate_code = AsyncMock(side_effect=RuntimeError("validator down"))
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate", surfaces=["outlet"], domain="mixture"
        )
        self.assertEqual(out["error_code"], "validation_failed")
        b.run_code.assert_not_awaited()

    async def test_missing_validate_seam_fails_closed(self):
        b = _backend(ARGS_OK)
        b.validate_code = None
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate", surfaces=["outlet"], domain="mixture"
        )
        self.assertEqual(out["error_code"], "validation_unavailable")
        b.run_code.assert_not_awaited()

    async def test_complete_discovery_rejects_a_name_the_case_does_not_have(self):
        b = _backend(ARGS_OK)
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate",
            surfaces=["ghost"], domain="mixture",
        )
        self.assertEqual(out["error_code"], "unknown_surface")
        self.assertEqual(out["unknown"], ["ghost"])
        self.assertTrue(out["surface_discovery"]["complete"])
        b.run_code.assert_not_awaited()

    async def test_truncated_allowed_values_are_not_treated_as_the_full_set(self):
        truncated = _args_with_allowed([f"wall-{index:02d}" for index in range(25)])
        report = (
            "Mass Flow Rate                                       [kg/s]\n"
            "------------------------------------------------------------------\n"
            "                         wall-31                          3.0\n"
            "                                Net                      3.0\n"
        )
        b = _backend(truncated, stdout=report)
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate",
            surfaces=["wall-31"], domain="mixture",
        )
        self.assertEqual(out["status"], "ok")
        self.assertFalse(out["surface_discovery"]["complete"])
        self.assertEqual(out["surface_discovery"]["listed_count"], 25)
        self.assertIn("truncated", out["surface_discovery"]["evidence"])
        b.run_code.assert_awaited()

    async def test_truncated_discovery_reports_missing_measurement_as_incomplete(self):
        truncated = _args_with_allowed([f"wall-{index:02d}" for index in range(25)])
        b = _backend(truncated, stdout=MASS_REPORT)
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate",
            surfaces=["ghost-zone"], domain="mixture",
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "result_incomplete")
        self.assertEqual(out["missing_surfaces"], ["ghost-zone"])
        self.assertEqual(out["evidence"], "solver-report-missing-row")
        self.assertIn("next_step", out)
        b.run_code.assert_awaited()

    async def test_empty_solver_report_is_never_ok_for_a_confirmed_surface(self):
        b = _backend(ARGS_OK, stdout="")
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate",
            surfaces=["outlet"], domain="mixture",
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "result_incomplete")
        self.assertEqual(out["missing_surfaces"], ["outlet"])
        self.assertEqual(out["reported_surfaces"], [])
        self.assertEqual(out["evidence"], "solver-report-empty")

    async def test_every_requested_surface_needs_a_parsed_row(self):
        report = (
            "Mass Flow Rate                                       [kg/s]\n"
            "------------------------------------------------------------------\n"
            "                          outlet                        -10.0\n"
            "                                Net                     -10.0\n"
        )
        b = _backend(ARGS_OK, stdout=report)
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate",
            surfaces=["outlet", "cold-inlet"], domain="mixture",
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "result_incomplete")
        self.assertEqual(out["reported_surfaces"], ["outlet"])
        self.assertEqual(out["missing_surfaces"], ["cold-inlet"])

    async def test_bracketed_surface_names_are_reported(self):
        args = _args_with_allowed(["wall[inlet]"])
        report = (
            "Mass Flow Rate                                       [kg/s]\n"
            "------------------------------------------------------------------\n"
            "                       wall[inlet]                          5.0\n"
        )
        b = _backend(args, stdout=report)
        out = await surface_integral_tool(
            b, operation="mass_flow_rate", field="mass_flow_rate",
            surfaces=["wall[inlet]"], domain="mixture",
        )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["values"], [{"surface": "wall[inlet]", "value": 5.0}])
        b.run_code.assert_awaited()

    async def test_flux_balance_without_denominator_reports_no_ratio(self):
        out = await flux_balance_tool(
            None, surface_flows={"cold-inlet": 5.0, "hot-inlet": 5.0, "outlet": -10.0}, units="kg/s"
        )
        self.assertEqual(out["units"], "kg/s")
        self.assertEqual(out["boundary_count"], 3)
        self.assertFalse(out["single_sided"])
        self.assertIsNone(out["denominator"])
        self.assertIsNone(out["relative_imbalance"])
        self.assertEqual(out["relative_imbalance_status"], "suppressed-denominator-not-declared")

    async def test_flux_balance_with_a_declared_denominator_reports_the_ratio(self):
        out = await flux_balance_tool(
            None,
            surface_flows={"cold-inlet": 5.0, "hot-inlet": 5.0, "outlet": -9.9},
            units="kg/s",
            denominator="total-inflow",
        )
        self.assertEqual(out["denominator_mode"], "total-inflow")
        self.assertAlmostEqual(out["denominator"], 10.0)
        self.assertAlmostEqual(out["relative_imbalance"], 0.1 / 10.0)

    async def test_flux_balance_rejects_an_unknown_denominator(self):
        out = await flux_balance_tool(
            None, surface_flows={"inlet": 1.0}, denominator="smallest-nonzero"
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "invalid_denominator")
        self.assertIn("next_step", out)

    async def test_flux_balance_single_sided_never_reports_a_ratio(self):
        out = await flux_balance_tool(
            None, surface_flows={"outlet": -10.0}, denominator="gross-flow"
        )
        self.assertTrue(out["single_sided"])
        self.assertIsNone(out["relative_imbalance"])
        self.assertEqual(out["relative_imbalance_status"], "suppressed-single-sided")


class GeneratedRootTests(unittest.TestCase):
    def test_external_codegen_root_is_preferred(self):
        import os
        import tempfile
        from unittest.mock import patch

        from pyfluent_mcp_compat.tools import _generated_root

        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"PYFLUENT_CODEGEN_OUTDIR": td}):
                self.assertEqual(str(_generated_root()), str(td).replace("\\", "\\"))

    def test_missing_external_root_is_not_silently_replaced(self):
        import os
        import tempfile
        from unittest.mock import patch

        from pyfluent_mcp_compat.tools import _generated_root

        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "nope")
            with patch.dict(os.environ, {"PYFLUENT_CODEGEN_OUTDIR": missing}):
                with self.assertRaises(FileNotFoundError):
                    _generated_root()


class AnsysRootResolutionTests(unittest.TestCase):
    def test_one_awp_root_is_the_only_safe_default(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from pyfluent_mcp_compat.tools import _resolve_ansys_root

        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"AWP_ROOT242": td}, clear=True):
                root, error = _resolve_ansys_root("", profile_manifest=None)
        self.assertIsNone(error)
        self.assertEqual(root, Path(td))

    def test_multiple_awp_roots_fail_closed(self):
        import os
        from unittest.mock import patch

        from pyfluent_mcp_compat.tools import _resolve_ansys_root

        with patch.dict(
            os.environ,
            {"AWP_ROOT242": "C:/ansys/v242", "AWP_ROOT251": "C:/ansys/v251"},
            clear=True,
        ):
            root, error = _resolve_ansys_root("", profile_manifest=None)
        self.assertIsNone(root)
        self.assertEqual(error["error_code"], "ambiguous-ansys-root")
        self.assertEqual(len(error["candidates"]), 2)

    def test_profile_manifest_binds_the_default_root(self):
        import json
        import tempfile
        from pathlib import Path

        from pyfluent_mcp_compat.tools import _resolve_ansys_root

        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            install = directory / "v242"
            manifest = directory / "profile.json"
            manifest.write_text(
                json.dumps({"source": {"ansys_root": str(install)}}),
                encoding="utf-8",
            )
            root, error = _resolve_ansys_root("", profile_manifest=manifest)
        self.assertIsNone(error)
        self.assertEqual(root, install)

    def test_explicit_root_must_match_the_profile_root(self):
        import json
        import tempfile
        from pathlib import Path

        from pyfluent_mcp_compat.tools import _resolve_ansys_root

        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            manifest = directory / "profile.json"
            manifest.write_text(
                json.dumps({"source": {"ansys_root": str(directory / "v242")}}),
                encoding="utf-8",
            )
            root, error = _resolve_ansys_root(
                str(directory / "v251"), profile_manifest=manifest
            )
        self.assertIsNone(root)
        self.assertEqual(error["error_code"], "ansys-root-profile-mismatch")


class _FakeReport:
    def to_dict(self):
        return {"verdict": "supported"}


class CompatibilityReportRootTests(unittest.IsolatedAsyncioTestCase):
    """The compatibility report resolves one root and never leaks the environment."""

    async def _report(self, *, ansys_root="", env=None, manifest_body=None):
        environment = dict(env or {})
        with tempfile.TemporaryDirectory() as td:
            manifest_path = None
            if manifest_body is not None:
                manifest_path = Path(td) / "profile-manifest.json"
                manifest_path.write_text(
                    manifest_body
                    if isinstance(manifest_body, str)
                    else json.dumps(manifest_body),
                    encoding="utf-8",
                )
                environment["OMP_PYFLUENT_PROFILE_MANIFEST"] = str(manifest_path)
            with patch.dict(os.environ, environment, clear=True), patch(
                "pyfluent_mcp_compat.tool_compat._discover_environment",
                return_value=_FakeReport(),
            ) as discover, patch(
                "pyfluent_mcp_compat.tool_compat.generated_root",
                return_value=Path(td) / "generated",
            ):
                out = await compatibility_report_tool(None, ansys_root=ansys_root)
        return out, discover, manifest_path

    async def test_single_awp_root_reaches_discovery(self):
        out, discover, _ = await self._report(env={"AWP_ROOT242": "C:/ansys/v242"})
        self.assertEqual(out["status"], "ok")
        self.assertEqual(
            str(discover.call_args.kwargs["ansys_root"]), str(Path("C:/ansys/v242"))
        )
        self.assertIsNone(discover.call_args.kwargs["profile_manifest"])

    async def test_ambiguous_awp_roots_fail_closed_without_leaking_the_environment(self):
        secret = "hunter2-secret-token"
        out, discover, _ = await self._report(
            env={
                "AWP_ROOT242": "C:/ansys/v242",
                "AWP_ROOT251": "C:/ansys/v251",
                "MY_SECRET_TOKEN": secret,
            }
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "ambiguous-ansys-root")
        self.assertEqual(
            {candidate["name"] for candidate in out["candidates"]},
            {"AWP_ROOT242", "AWP_ROOT251"},
        )
        self.assertIn("next_step", out)
        self.assertNotIn(secret, json.dumps(out))
        discover.assert_not_called()

    async def test_profile_manifest_root_is_the_default_even_with_awp_roots_set(self):
        out, discover, manifest_path = await self._report(
            manifest_body={"source": {"ansys_root": "C:\\ansys\\v242"}},
            env={"AWP_ROOT251": "C:/ansys/v251"},
        )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(
            str(discover.call_args.kwargs["ansys_root"]), str(Path("C:\\ansys\\v242"))
        )
        self.assertEqual(discover.call_args.kwargs["profile_manifest"], manifest_path)

    async def test_explicit_root_may_differ_in_case_and_separators_from_the_profile_root(self):
        out, discover, manifest_path = await self._report(
            ansys_root="c:/ANSYS/v242/",
            manifest_body={"source": {"ansys_root": "C:\\ansys\\v242"}},
        )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(
            str(discover.call_args.kwargs["ansys_root"]),
            str(Path("c:/ANSYS/v242/")),
        )
        self.assertEqual(discover.call_args.kwargs["profile_manifest"], manifest_path)

    async def test_explicit_root_mismatch_is_fail_closed_without_leaking_the_environment(self):
        secret = "hunter2-secret-token"
        out, discover, _ = await self._report(
            ansys_root="C:/other/v242",
            manifest_body={"source": {"ansys_root": "C:\\ansys\\v242"}},
            env={"MY_SECRET_TOKEN": secret},
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "ansys-root-profile-mismatch")
        self.assertIn("next_step", out)
        self.assertNotIn(secret, json.dumps(out))
        discover.assert_not_called()

    async def test_manifest_without_ansys_root_is_a_profile_configuration_error(self):
        out, discover, _ = await self._report(
            manifest_body={"source": {"product_version": "24.2.0"}}
        )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "profile_configuration_error")
        self.assertEqual(out["reason"], "manifest-missing-ansys-root")
        discover.assert_not_called()

    async def test_missing_and_unreadable_manifests_are_profile_configuration_errors(self):
        out, discover, _ = await self._report(
            env={"OMP_PYFLUENT_PROFILE_MANIFEST": "missing-profile.json"}
        )
        self.assertEqual(out["error_code"], "profile_configuration_error")
        self.assertEqual(out["reason"], "manifest-missing")
        discover.assert_not_called()
        out, discover, _ = await self._report(manifest_body="{not-json")
        self.assertEqual(out["error_code"], "profile_configuration_error")
        self.assertEqual(out["reason"], "manifest-unreadable")
        discover.assert_not_called()


def _with_domain(names):
    args = {
        "argument_names": ["surface_names", "current_domain"],
        "arguments": {
            "surface_names": {
                "type_hint": "StringList",
                "is_active": True,
                "allowed_values": ["outlet", "cold-inlet", "hot-inlet"],
            },
            "current_domain": {"allowed_values": list(names)},
        },
    }
    return args


class DomainResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_several_domains_do_not_default_to_mixture(self):
        backend = _backend(_with_domain(["mixture", "phase-2"]))
        out = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["outlet"],
        )
        self.assertEqual(out["error_code"], "domain_required")
        self.assertEqual(out["allowed_domains"], ["mixture", "phase-2"])
        backend.run_code.assert_not_awaited()

    async def test_the_only_discovered_domain_is_used_when_omitted(self):
        backend = _backend(_with_domain(["phase-2"]))
        out = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["outlet"],
        )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["domain"], "phase-2")
        self.assertIn("current_domain='phase-2'", backend.run_code.await_args.args[0])

    async def test_an_explicit_domain_outside_a_complete_list_is_rejected(self):
        backend = _backend(_with_domain(["mixture"]))
        out = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["outlet"],
            domain="vapor",
        )
        self.assertEqual(out["error_code"], "unknown_domain")
        backend.run_code.assert_not_awaited()

    async def test_an_empty_domain_list_uses_the_untruncated_query(self):
        backend = _backend(_with_domain([]))
        backend.get_allowed_values = AsyncMock(
            return_value={
                "results/report/surface_integrals/mass_flow_rate/current_domain": ["fluid"]
            }
        )
        out = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["outlet"],
        )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["domain"], "fluid")
        self.assertTrue(out["domain_discovery"]["complete"])

    async def test_a_failed_domain_query_does_not_invent_mixture(self):
        backend = _backend(_with_domain([]))
        backend.get_allowed_values = AsyncMock(side_effect=RuntimeError("domain probe down"))
        out = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["outlet"],
        )
        self.assertEqual(out["error_code"], "domain_required")
        self.assertIn("domain probe down", out["domain_discovery"]["evidence"])
        backend.run_code.assert_not_awaited()

    async def test_inactive_single_phase_domain_omits_current_domain_when_omitted(self):
        args = _with_domain([])
        args["arguments"]["current_domain"] = {"type_hint": "String", "is_active": False}
        backend = _backend(args)
        out = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["outlet"],
        )
        self.assertEqual(out["status"], "ok")
        self.assertIsNone(out["domain"])
        self.assertFalse(out["domain_discovery"]["active"])
        code = backend.run_code.await_args.args[0]
        self.assertNotIn("current_domain=", code)

    async def test_inactive_report_of_and_current_domain_both_omitted(self):
        args = _with_domain([])
        args["arguments"]["current_domain"] = {"type_hint": "String", "is_active": False}
        args["arguments"]["report_of"] = {"type_hint": "String", "is_active": False}
        backend = _backend(args)
        out = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["outlet"],
        )
        self.assertEqual(out["status"], "ok")
        code = backend.run_code.await_args.args[0]
        self.assertNotIn("report_of=", code)
        self.assertNotIn("current_domain=", code)
        self.assertIn("surface_names=['outlet']", code)


FLUX_REPORT = """Mass Flow Rate                                       [kg/s]
------------------------------------------------------------------
                           inlet                         10.0
                          outlet                         -9.0
                             Net                          1.0
"""


def _flux_backend(stdout=FLUX_REPORT):
    backend = AsyncMock()
    backend.get_command_arguments = AsyncMock(
        return_value={
            "arguments": {
                "zones": {"is_active": True, "allowed_values": ["inlet", "outlet"]},
                "domain": {"allowed_values": ["mixture"]},
            }
        }
    )
    backend.get_active_status = AsyncMock(
        return_value={"results": {"results/report/fluxes/mass_flow": True}}
    )
    backend.validate_code = AsyncMock(return_value=_validation())
    backend.run_code = AsyncMock(
        return_value=SimpleNamespace(status="ok", stdout=stdout, stderr="", error_code=None)
    )
    return backend


class BoundaryFluxToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_mass_flow_uses_domain_and_zones_and_does_not_write_a_file(self):
        backend = _flux_backend()
        out = await boundary_flux_tool(backend, zones=["inlet", "outlet"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["accuracy"], "flux-report")
        self.assertEqual(out["domain"], "mixture")
        self.assertFalse(out["write_to_file"])
        self.assertAlmostEqual(out["net"], 1.0)
        self.assertEqual(out["record"]["accuracy"], "flux-report")
        self.assertEqual(out["record"]["command"], "results/report/fluxes/mass_flow")
        self.assertEqual(
            out["record"]["surfaces"],
            [{"name": "inlet", "value": 10.0}, {"name": "outlet", "value": -9.0}],
        )
        self.assertAlmostEqual(out["record"]["reported_net"], 1.0)
        self.assertAlmostEqual(out["record"]["recomputed_net"], 1.0)
        self.assertAlmostEqual(out["record"]["net_difference"], 0.0)
        self.assertEqual(len(out["stdout_sha256"]), 64)
        code = backend.run_code.await_args.args[0]
        self.assertIn("results.report.fluxes.mass_flow", code)
        self.assertIn("write_to_file=False", code)
        self.assertIn("zones=['inlet', 'outlet']", code)
        self.assertNotIn("boundaries", code)
        self.assertNotIn("current_domain", code)
        self.assertNotIn("file_name", code)

    async def test_a_missing_zone_row_is_an_incomplete_measurement(self):
        backend = _flux_backend(stdout="inlet 10.0\n")
        out = await boundary_flux_tool(
            backend, zones=["inlet", "outlet"], domain="mixture"
        )
        self.assertEqual(out["error_code"], "result_incomplete")
        self.assertEqual(out["missing_zones"], ["outlet"])

    async def test_inactive_single_phase_domain_succeeds_without_domain_arg(self):
        backend = _flux_backend()
        backend.get_command_arguments = AsyncMock(
            return_value={
                "arguments": {
                    "zones": {"is_active": True, "allowed_values": ["inlet", "outlet"]},
                    "domain": {"type_hint": "String", "is_active": False},
                }
            }
        )
        out = await boundary_flux_tool(backend, zones=["inlet", "outlet"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["accuracy"], "flux-report")
        self.assertIsNone(out["domain"])
        self.assertFalse(out["domain_discovery"]["active"])
        code = backend.run_code.await_args.args[0]
        self.assertIn("zones=['inlet', 'outlet'], write_to_file=False", code)
        self.assertNotIn("domain=", code)
        self.assertNotIn("physics=", code)
        self.assertNotIn("file_name", code)

    async def test_inactive_single_phase_domain_with_explicit_domain_omits_domain_in_code(self):
        backend = _flux_backend()
        backend.get_command_arguments = AsyncMock(
            return_value={
                "arguments": {
                    "zones": {"is_active": True, "allowed_values": ["inlet", "outlet"]},
                    "domain": {"type_hint": "String", "is_active": False},
                }
            }
        )
        out = await boundary_flux_tool(backend, zones=["inlet", "outlet"], domain="mixture")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["domain"], "mixture")
        code = backend.run_code.await_args.args[0]
        self.assertNotIn("domain=", code)

    async def test_non_finite_flux_output_is_rejected(self):
        backend = _flux_backend(stdout="Mass Flow Rate [kg/s]\ninlet NaN\noutlet -9.0\n")
        out = await boundary_flux_tool(backend, zones=["inlet", "outlet"], domain="mixture")
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "result_not_finite")


    async def test_a_busy_solver_is_not_reported_as_a_path_probe_failure(self):
        backend = _flux_backend()
        backend.get_command_arguments = AsyncMock(
            side_effect=OperationInProgressError("run_code is still running")
        )
        out = await boundary_flux_tool(backend, zones=["inlet", "outlet"])
        self.assertEqual(out["error_code"], "operation_in_progress")
        self.assertIn("do not retry", out["next_step"])
        self.assertNotIn("retry once", out["next_step"])
        backend.run_code.assert_not_awaited()

        backend.get_command_arguments = AsyncMock(
            return_value={
                "arguments": {
                    "surface_names": {"is_active": True, "allowed_values": ["outlet"]},
                    "domain": {"allowed_values": ["mixture"]},
                }
            }
        )
        backend.get_active_status = AsyncMock(
            side_effect=OperationInProgressError("run_code is still running")
        )
        integral = await surface_integral_tool(
            backend,
            operation="mass_flow_rate",
            field="mass_flow_rate",
            surfaces=["outlet"],
        )
        self.assertEqual(integral["error_code"], "operation_in_progress")
        self.assertIn("do not retry", integral["next_step"])
        self.assertNotIn("retry once", integral["next_step"])

    async def test_registered_errors_keep_identity_and_producer_class(self):
        tool = next(
            item for item in companion_domain_tools() if item.spec.name == "compute_flux_balance"
        )
        out = await tool.handler(None, surface_flows={"inlet": "nope"})
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "invalid_flux_value")
        self.assertEqual(out["tool"], "compute_flux_balance")
        self.assertEqual(out["route"], COMPAT_ROUTE)
        self.assertEqual(out["error_class"], "precondition")
        self.assertIn("recovery", out)

_PLOT_RUN = "pyfluent_mcp_compat._adapter_base.run_script"


def _plot_child(payload: dict) -> ScriptRun:
    return ScriptRun(returncode=0, stdout=RESULT_MARKER + json.dumps(payload), stderr="")


def _stub_files(directory: Path, formats: tuple[str, ...] = ("png", "pdf", "svg")) -> dict:
    files: dict[str, str] = {}
    for fmt in formats:
        path = directory / f"xy.{fmt}"
        if fmt == "png":
            path.write_bytes(b"\x89PNG\r\n\x1a\nstub")
        elif fmt == "pdf":
            path.write_bytes(b"%PDF-1.4\nstub")
        else:
            path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>')
        files[fmt] = str(path)
    return files


def _plot_ok(directory: Path, files: dict[str, str]) -> dict:
    return {
        "tool": "render_xy_plot",
        "mode": "series",
        "backend": "Agg",
        "matplotlib_version": "3.11.2",
        "width": 720,
        "height": 480,
        "dpi": 120,
        "bytes": 12,
        "point_count": 5,
        "non_blank_fraction": 0.02,
        "ink_pixels": 500,
        "x_limits": [-0.5, 3.5],
        "y_limits": [4.5, -0.5],
        "x_data_limits": [0.0, 3.0],
        "y_data_limits": [0.0, 4.0],
        "warnings": [],
        "axes": {
            "x": {"label": "distance (m)", "units": "m", "definition": None, "inverted": False},
            "y": {"label": "pressure (Pa)", "units": "Pa", "definition": "gauge", "inverted": True},
        },
        "series": [
            {
                "source": "derived/profile.csv",
                "label": "line series",
                "kind": "line",
                "point_count": 3,
                "x_units": "m",
                "y_units": "Pa",
                "x_data_limits": [0.0, 2.0],
                "y_data_limits": [1.0, 3.0],
            }
        ],
        "files": {fmt: {"path": path, "bytes": Path(path).stat().st_size} for fmt, path in files.items()},
    }


def _json_types(prop: dict) -> set:
    if "anyOf" in prop:
        return {branch.get("type") for branch in prop["anyOf"]}
    return {prop.get("type")}


class RenderXyPlotSurfaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        env = patch.dict(os.environ, {"OMP_PYFLUENT_PLOT_PYTHON": sys.executable})
        env.start()
        self.addCleanup(env.stop)

    async def test_public_schema_declares_series_fields_and_relaxes_legacy_required(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}
        schema = tools["render_xy_plot"].parameters
        properties = schema["properties"]
        for name in (
            "x", "y", "out_png", "title", "xlabel", "ylabel", "series",
            "x_units", "y_units", "x_definition", "y_definition",
            "invert_y", "formats", "source_run_dir",
        ):
            self.assertIn(name, properties, name)
        self.assertIn("array", _json_types(properties["series"]))
        array_branch = next(branch for branch in properties["series"]["anyOf"] if branch.get("type") == "array")
        item = array_branch["items"]
        if "$ref" in item:
            item = schema["$defs"][item["$ref"].split("/")[-1]]
        self.assertTrue({"source", "label"} <= set(item["required"]))
        self.assertEqual(
            set(item["properties"]["kind"]["enum"]),
            {"line", "scatter", "bar", "histogram", "spectrum"},
        )
        self.assertTrue({"x_col", "y_col", "bins", "sort_x"} <= set(item["properties"]))
        self.assertIn("boolean", _json_types(properties["invert_y"]))
        # A pure series call must validate on the wire without x/y/out_png.
        self.assertFalse({"x", "y", "out_png"} & set(schema.get("required", [])))

    async def test_series_with_top_level_xy_is_rejected_before_any_child(self):
        with patch(_PLOT_RUN) as runner:
            out = await render_xy_plot_tool(
                None,
                x=[0.0, 1.0],
                y=[0.0, 1.0],
                series=[{"source": "inline", "label": "s", "x": [0.0], "y": [1.0]}],
                out_png=str(self.root / "xy.png"),
            )
        self.assertEqual(out["error_code"], "invalid_arguments")
        self.assertIn("mutually exclusive", out["message"])
        runner.assert_not_called()

    async def test_legacy_single_series_call_keeps_the_original_receipt(self):
        files = _stub_files(self.root, ("png",))
        payload = _plot_ok(self.root, files)
        payload["mode"] = "legacy"
        with patch(_PLOT_RUN, return_value=_plot_child(payload)) as runner:
            out = await render_xy_plot_tool(
                None,
                x=[0.0, 1.0, 2.0],
                y=[0.0, 1.0, 2.0],
                out_png=files["png"],
                title="Legacy",
                xlabel="x (m)",
                ylabel="p (Pa)",
            )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["mode"], "legacy")
        for key in (
            "bytes", "width", "height", "dpi", "point_count", "non_blank_fraction",
            "ink_pixels", "x_limits", "y_limits", "x_data_limits", "y_data_limits",
            "warnings", "backend", "matplotlib_version", "out_png", "provenance", "tool",
        ):
            self.assertIn(key, out, key)
        self.assertNotIn("axes", out)
        self.assertNotIn("series", out)
        self.assertNotIn("files", out)
        stdin = json.loads(runner.call_args.args[1])
        self.assertEqual(stdin["mode"], "legacy")
        self.assertEqual(stdin["x"], [0.0, 1.0, 2.0])
        self.assertEqual(stdin["ylabel"], "p (Pa)")

    async def test_unequal_length_series_are_rejected(self):
        with patch(_PLOT_RUN) as runner:
            out = await render_xy_plot_tool(
                None,
                series=[{"source": "inline", "label": "s", "x": [0.0, 1.0], "y": [1.0]}],
                out_png=str(self.root / "xy.png"),
            )
        self.assertEqual(out["error_code"], "invalid_arguments")
        self.assertIn("lengths differ", out["message"])
        runner.assert_not_called()

    async def test_incompatible_units_overlay_is_rejected(self):
        series = [
            {"source": "a", "label": "a", "x": [0.0, 1.0], "y": [1.0, 2.0], "y_units": "Pa"},
            {"source": "b", "label": "b", "x": [0.0, 1.0], "y": [3.0, 4.0], "y_units": "K"},
        ]
        with patch(_PLOT_RUN) as runner:
            out = await render_xy_plot_tool(
                None, series=series, x_units="m", y_units="Pa",
                out_png=str(self.root / "xy.png"),
            )
        self.assertEqual(out["error_code"], "incompatible_units")
        runner.assert_not_called()

    async def test_overlay_without_explicit_axis_units_is_rejected(self):
        series = [
            {"source": "a", "label": "a", "x": [0.0, 1.0], "y": [1.0, 2.0]},
            {"source": "b", "label": "b", "x": [0.0, 1.0], "y": [3.0, 4.0]},
        ]
        with patch(_PLOT_RUN) as runner:
            out = await render_xy_plot_tool(
                None, series=series, out_png=str(self.root / "xy.png")
            )
        self.assertEqual(out["error_code"], "incompatible_units")
        self.assertIn("explicit", out["message"])
        runner.assert_not_called()

    async def test_run_relative_source_file_is_loaded_and_provenance_kept(self):
        data_dir = self.root / "derived"
        data_dir.mkdir()
        (data_dir / "profile.csv").write_text("x,y\n0,1\n1,2\n2,3\n", encoding="utf-8")
        files = _stub_files(self.root, ("png",))
        payload = _plot_ok(self.root, files)
        with patch(_PLOT_RUN, return_value=_plot_child(payload)) as runner:
            out = await render_xy_plot_tool(
                None,
                series=[
                    {
                        "source": "derived/profile.csv",
                        "label": "line series",
                        "kind": "line",
                    }
                ],
                x_units="m",
                y_units="Pa",
                source_run_dir=str(self.root),
                out_png=files["png"],
            )
        self.assertEqual(out["status"], "ok")
        stdin = json.loads(runner.call_args.args[1])
        self.assertEqual(stdin["series"][0]["x"], [0.0, 1.0, 2.0])
        self.assertEqual(stdin["series"][0]["y"], [1.0, 2.0, 3.0])
        self.assertEqual(stdin["series"][0]["source"], "derived/profile.csv")
        self.assertEqual(out["series"][0]["source"], "derived/profile.csv")
        self.assertEqual(out["series"][0]["label"], "line series")
        self.assertEqual(out["series"][0]["kind"], "line")
        self.assertTrue(out["axes"]["y"]["inverted"])

    async def test_unsupported_format_is_rejected(self):
        with patch(_PLOT_RUN) as runner:
            out = await render_xy_plot_tool(
                None,
                series=[{"source": "inline", "label": "s", "x": [0.0, 1.0], "y": [1.0, 2.0]}],
                formats=["jpg"],
                out_png=str(self.root / "xy.png"),
            )
        self.assertEqual(out["error_code"], "invalid_arguments")
        self.assertIn("formats", out["message"])
        runner.assert_not_called()

    async def test_real_series_call_writes_all_formats_with_full_receipt(self):
        with patch.dict(os.environ, {"OMP_PYFLUENT_PLOT_PYTHON": sys.executable}):
            out = await render_xy_plot_tool(
                None,
                series=[
                    {
                        "source": "solver:monitors/cp",
                        "label": "line",
                        "kind": "line",
                        "x": [0.0, 1.0, 2.0],
                        "y": [1.0, 2.0, 1.5],
                    },
                    {
                        "source": "solver:monitors/cp-points",
                        "label": "scatter",
                        "x": [0.5, 1.5],
                        "y": [2.5, 0.5],
                    },
                ],
                x_units="m",
                y_units="Pa",
                x_definition="distance from inlet",
                y_definition="gauge pressure",
                invert_y=True,
                formats=["png", "pdf", "svg"],
                out_png=str(self.root / "xy.png"),
            )
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["mode"], "series")
        for fmt in ("png", "pdf", "svg"):
            self.assertIn(fmt, out["files"])
            path = Path(out["files"][fmt]["path"])
            self.assertTrue(path.is_file(), str(path))
            self.assertGreater(out["files"][fmt]["bytes"], 0)
        self.assertEqual(out["axes"]["x"]["definition"], "distance from inlet")
        self.assertEqual(out["axes"]["y"]["definition"], "gauge pressure")
        self.assertTrue(out["axes"]["y"]["inverted"])
        self.assertGreater(out["y_limits"][0], out["y_limits"][1])
        self.assertEqual([item["kind"] for item in out["series"]], ["line", "scatter"])
        self.assertTrue(all("x" not in item and "y" not in item for item in out["series"]))
