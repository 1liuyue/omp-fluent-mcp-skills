"""Contract tests for the peripheral domain tools (DPF, Workbench, plotting).

Every test fakes the subprocess boundary (``_adapter_base.run_script``),
so no real DPF or Workbench server is started here.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pyfluent_mcp_compat._adapter_base import (
    DPF_INTERPRETER_ENV,
    PLOT_INTERPRETER_ENV,
    RESULT_MARKER,
    WORKBENCH_INTERPRETER_ENV,
    ScriptRun,
    parse_child_result,
    run_script,
)
from pyfluent_mcp_compat.adapter_dpf import dpf_probe_results_tool
from pyfluent_mcp_compat.adapter_plot import render_xy_plot_tool
from pyfluent_mcp_compat.adapter_workbench import workbench_status_tool
from pyfluent_mcp_compat.tools import companion_domain_tools

_RUN = "pyfluent_mcp_compat._adapter_base.run_script"


def _clean_env(**overrides: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("OMP_PYFLUENT_") and key != "AWP_ROOT242"
    }
    env.update(overrides)
    return env


def _stdout(payload: dict) -> str:
    return "DPF server banner\nnoise\n" + RESULT_MARKER + json.dumps(payload) + "\n"


def _run(payload: dict, *, returncode: int = 0, stderr: str = "") -> ScriptRun:
    return ScriptRun(returncode=returncode, stdout=_stdout(payload), stderr=stderr)


_DPF_OK = {
    "tool": "dpf_probe_results",
    "packages": {"ansys-dpf-core": "0.12.1"},
    "server": {"type": "InProcessServer", "version": "8.2", "mode": "InProcessServer"},
    "result_info": {"available_results": ["velocity"], "result_count": 1},
    "mesh_info": {"num_nodes": 10, "face_zones": {"14": "inlet"}},
    "time": {"n_sets": 1, "selected_time_set": 1},
    "sample": {
        "field": "velocity-magnitude",
        "unit": "m/s",
        "count": 10,
        "finite_count": 10,
        "min": 0.0,
        "max": 2.0,
        "mean": 1.0,
    },
    "cleanup": {"ok": True, "mode": "InProcessServer", "shutdown_called": True},
    "inputs_before": {
        "cas": {"path": "x.cas.h5", "size": 1, "mtime_ns": 1},
        "dat": {"path": "x.dat.h5", "size": 2, "mtime_ns": 2},
    },
    "inputs_unchanged": True,
    "warnings": [],
    "wrote_files": False,
}

_DPF_FLUX_OK = {
    "tool": "dpf_probe_results",
    "packages": {"ansys-dpf-core": "0.12.1"},
    "server": {"type": "InProcessServer", "version": "8.2", "mode": "InProcessServer"},
    "result_info": {"available_results": ["velocity"], "result_count": 1},
    "mesh_info": {"num_nodes": 10, "face_zones": {"14": "outlet"}},
    "time": {"n_sets": 1, "selected_time_set": 1},
    "sample": {},
    "flux": {
        "quantity": "surface-flux",
        "surface": "outlet",
        "zone": {"kind": "face", "zone_id": 14, "name": "outlet"},
        "operator": "result.mass_flow_rate",
        "time_set": 1,
        "units": "kg/s",
        "location": "Faces",
        "face_count": 22438,
        "finite_count": 22438,
        "total_kg_s": 795.0567400308521,
        "per_face_min_kg_s": 0.00309564931779148,
        "per_face_max_kg_s": 0.056242902253565444,
        "per_face_mean_kg_s": 0.03543349407393048,
        "area_m2": {
            "count": 22438,
            "finite_count": 22438,
            "sum": 47.77932353117452,
            "min": 1e-06,
            "max": 0.01,
            "matches_flux_face_count": True,
        },
        "per_zone": [{"zone_id": 14, "time": 1, "count": 22438, "sum_kg_s": 795.0567400308521}],
    },
    "cleanup": {"ok": True, "mode": "InProcessServer", "shutdown_called": True},
    "inputs_before": {
        "cas": {"path": "x.cas.h5", "size": 1, "mtime_ns": 1},
        "dat": {"path": "x.dat.h5", "size": 2, "mtime_ns": 2},
    },
    "inputs_unchanged": True,
    "warnings": [],
    "wrote_files": False,
}

_WORKBENCH_OK = {
    "tool": "workbench_status",
    "packages": {"ansys-workbench-core": "0.14.0"},
    "requested_version": "242",
    "show_gui": False,
    "launched": True,
    "server_version_property": 242,
    "state": {
        "framework_version": "24.2",
        "server_working_directory": "C:/tmp/server",
        "workbench_python_version": "2.7.4 (IronPython)",
        "server_process_cwd": "C:\\Windows\\system32",
        "message_count": 0,
    },
    "endpoint": {"host": "localhost", "port": 51897, "workbench_process_pid": 11620},
    "workdir_mode": "temp",
    "cleanup": {
        "ok": True,
        "exit_called": True,
        "workbench_process_pid": 11620,
        "pid_alive_after_exit": False,
        "port_open_after_exit": False,
    },
    "wrote_files": False,
}

_PLOT_OK = {
    "tool": "render_xy_plot",
    "matplotlib_version": "3.11.2",
    "backend": "Agg",
    "width": 720,
    "height": 480,
    "dpi": 120,
    "point_count": 3,
    "non_blank_fraction": 0.01,
    "ink_pixels": 3456,
    "x_limits": [-0.3, 2.3],
    "y_limits": [-0.3, 2.3],
    "x_data_limits": [0.0, 2.0],
    "y_data_limits": [0.0, 2.0],
    "bytes": 4,
    "warnings": [],
}


class DpfProbeToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cas = self.root / "M180_80pct.cas.h5"
        self.dat = self.root / "M180_80pct.dat.h5"
        self.cas.write_bytes(b"cas")
        self.dat.write_bytes(b"dat")

    async def test_success_returns_the_parsed_child_payload(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(_DPF_OK)) as runner:
            out = await dpf_probe_results_tool(
                None, cas=str(self.cas), dat=str(self.dat), surface="inlet"
            )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["tool"], "dpf_probe_results")
        self.assertEqual(out["sample"]["unit"], "m/s")
        self.assertEqual(out["sample"]["mean"], 1.0)
        self.assertTrue(out["cleanup"]["ok"])
        self.assertFalse(out["wrote_files"])
        self.assertNotIn("report_path", out)
        argv, stdin_payload = runner.call_args.args
        self.assertEqual(argv[0], sys.executable)
        worker_file = Path(argv[1])
        self.assertEqual(worker_file.name, "dpf_runner.py")
        self.assertTrue(worker_file.is_file())
        worker_source = worker_file.read_text(encoding="utf-8")
        from pyfluent_mcp_compat._workers._protocol import MARKER as PROTOCOL_MARKER

        self.assertEqual(PROTOCOL_MARKER, RESULT_MARKER)
        self.assertIn("run_worker_main", worker_source)
        self.assertIn("InProcessServer", worker_source)
        self.assertEqual(json.loads(stdin_payload)["quantity"], "field-stats")
        self.assertEqual(runner.call_args.kwargs["cwd"], tempfile.gettempdir())

    async def test_missing_interpreter_env_is_fail_closed(self):
        with patch.dict(
            os.environ, _clean_env(**{"AWP_ROOT242": str(self.root)}), clear=True
        ), patch(_RUN) as runner:
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "environment_not_configured")
        self.assertIn(DPF_INTERPRETER_ENV, out["message"])
        runner.assert_not_called()

    async def test_missing_ansys_root_is_fail_closed(self):
        with patch.dict(
            os.environ, _clean_env(**{DPF_INTERPRETER_ENV: sys.executable}), clear=True
        ), patch(_RUN) as runner:
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["error_code"], "environment_not_configured")
        self.assertIn("AWP_ROOT242", out["message"])
        runner.assert_not_called()

    async def test_missing_interpreter_path_is_reported(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{
                    DPF_INTERPRETER_ENV: str(self.root / "missing-python.exe"),
                    "AWP_ROOT242": str(self.root),
                }
            ),
            clear=True,
        ), patch(_RUN) as runner:
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["error_code"], "interpreter_missing")
        runner.assert_not_called()

    async def test_environment_failure_creates_no_out_dir(self):
        target = self.root / "would-be-created"
        with patch.dict(
            os.environ, _clean_env(**{"AWP_ROOT242": str(self.root)}), clear=True
        ), patch(_RUN) as runner:
            out = await dpf_probe_results_tool(
                None, cas=str(self.cas), dat=str(self.dat), out_dir=str(target)
            )
        self.assertEqual(out["error_code"], "environment_not_configured")
        self.assertFalse(target.exists())
        runner.assert_not_called()

    async def test_missing_input_is_reported_before_any_subprocess(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN) as runner:
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.root / "nope.dat.h5"))
        self.assertEqual(out["error_code"], "input_missing")
        runner.assert_not_called()

    async def test_non_zero_exit_surfaces_the_stderr_tail(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(
            _RUN,
            return_value=ScriptRun(returncode=3, stdout="", stderr="Traceback: boom\n"),
        ):
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["error_code"], "script_failed")
        self.assertEqual(out["returncode"], 3)
        self.assertIn("boom", out["stderr_tail"])

    async def test_malformed_child_json_is_reported(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(
            _RUN,
            return_value=ScriptRun(
                returncode=0, stdout=RESULT_MARKER + "{not json", stderr=""
            ),
        ):
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["error_code"], "result_parse_failed")
        self.assertIn("JSON", out["message"])

    async def test_failed_server_cleanup_is_an_error(self):
        payload = json.loads(json.dumps(_DPF_OK))
        payload["cleanup"] = {"ok": False, "shutdown_called": False}
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(payload)):
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "cleanup_failed")
        self.assertFalse(out["cleanup"]["ok"])

    async def test_changed_inputs_are_an_error(self):
        payload = json.loads(json.dumps(_DPF_OK))
        payload["inputs_unchanged"] = False
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(payload)):
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["error_code"], "input_modified")

    async def test_omitting_out_dir_writes_nothing(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(_DPF_OK)) as runner, patch.object(
            Path, "mkdir"
        ) as mkdir:
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["status"], "ok")
        mkdir.assert_not_called()
        self.assertFalse(out["wrote_files"])
        self.assertNotIn("report_path", out)

    async def test_child_reported_error_is_forwarded_with_its_code(self):
        payload = {
            "tool": "dpf_probe_results",
            "cleanup": {"ok": True},
            "error": {
                "code": "field_not_available",
                "message": "field 'bogus' is not exposed by this reader",
                "available_fields": ["velocity"],
            },
        }
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(payload)):
            out = await dpf_probe_results_tool(
                None, cas=str(self.cas), dat=str(self.dat), field="bogus"
            )
        self.assertEqual(out["error_code"], "field_not_available")
        self.assertEqual(out["details"]["available_fields"], ["velocity"])


    async def test_surface_flux_returns_the_per_face_total_in_kg_s(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(_DPF_FLUX_OK)) as runner:
            out = await dpf_probe_results_tool(
                None,
                cas=str(self.cas),
                dat=str(self.dat),
                surface="outlet",
                quantity="surface-flux",
            )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["tool"], "dpf_probe_results")
        self.assertEqual(out["quantity"], "surface-flux")
        flux = out["flux"]
        self.assertEqual(flux["units"], "kg/s")
        self.assertAlmostEqual(flux["total_kg_s"], 795.0567400308521, places=9)
        self.assertEqual(flux["face_count"], 22438)
        self.assertEqual(flux["operator"], "result.mass_flow_rate")
        self.assertTrue(flux["area_m2"]["matches_flux_face_count"])
        self.assertIsNone(out["sample"])
        self.assertTrue(out["cleanup"]["ok"])
        argv, stdin_payload = runner.call_args.args
        self.assertEqual(json.loads(stdin_payload)["quantity"], "surface-flux")
        worker_source = Path(argv[1]).read_text(encoding="utf-8")
        self.assertIn("result.mass_flow_rate", worker_source)
        self.assertIn("geo.faces_area", worker_source)
        self.assertNotIn("results.report.surface_integrals", worker_source)

    async def test_field_stats_stays_the_default_quantity(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(_DPF_OK)) as runner:
            out = await dpf_probe_results_tool(None, cas=str(self.cas), dat=str(self.dat))
        self.assertEqual(out["quantity"], "field-stats")
        self.assertNotIn("flux", out)
        argv, stdin_payload = runner.call_args.args
        self.assertEqual(Path(argv[1]).name, "dpf_runner.py")
        self.assertEqual(json.loads(stdin_payload)["quantity"], "field-stats")

    async def test_quantity_alias_is_normalized(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(_DPF_FLUX_OK)) as runner:
            out = await dpf_probe_results_tool(
                None,
                cas=str(self.cas),
                dat=str(self.dat),
                surface="outlet",
                quantity=" Surface_Flux ",
            )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["quantity"], "surface-flux")
        argv, stdin_payload = runner.call_args.args
        self.assertEqual(Path(argv[1]).name, "dpf_runner.py")
        self.assertEqual(json.loads(stdin_payload)["quantity"], "surface-flux")

    async def test_unknown_quantity_is_rejected_before_any_subprocess(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN) as runner:
            out = await dpf_probe_results_tool(
                None, cas=str(self.cas), dat=str(self.dat), quantity="mass-flow"
            )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "invalid_arguments")
        self.assertEqual(out["argument"], "quantity")
        self.assertEqual(out["allowed_values"], ["field-stats", "surface-flux"])
        runner.assert_not_called()

    async def test_surface_flux_without_a_surface_is_rejected_before_any_subprocess(self):
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN) as runner:
            out = await dpf_probe_results_tool(
                None, cas=str(self.cas), dat=str(self.dat), quantity="surface-flux"
            )
        self.assertEqual(out["error_code"], "invalid_arguments")
        self.assertEqual(out["argument"], "surface")
        self.assertIn("face zone", out["message"])
        runner.assert_not_called()

    async def test_surface_flux_without_a_numeric_total_is_a_structured_error(self):
        payload = json.loads(json.dumps(_DPF_FLUX_OK))
        payload["flux"] = {"quantity": "surface-flux", "units": "kg/s"}
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(payload)):
            out = await dpf_probe_results_tool(
                None,
                cas=str(self.cas),
                dat=str(self.dat),
                surface="outlet",
                quantity="surface-flux",
            )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "result_incomplete")
        self.assertNotIn("status", out["flux"])

    async def test_surface_flux_with_a_non_finite_total_is_a_structured_error(self):
        payload = json.loads(json.dumps(_DPF_FLUX_OK))
        payload["flux"]["total_kg_s"] = float("nan")
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(payload)):
            out = await dpf_probe_results_tool(
                None,
                cas=str(self.cas),
                dat=str(self.dat),
                surface="outlet",
                quantity="surface-flux",
            )
        self.assertEqual(out["error_code"], "result_not_finite")
        self.assertIn("non-finite", out["message"])

    async def test_surface_flux_child_error_is_forwarded_with_its_code(self):
        payload = {
            "tool": "dpf_probe_results",
            "cleanup": {"ok": True},
            "error": {
                "code": "surface_not_face_zone",
                "message": "surface-flux needs a face zone",
                "zone": {"kind": "cell", "zone_id": 3, "name": "fluid"},
            },
        }
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(payload)):
            out = await dpf_probe_results_tool(
                None,
                cas=str(self.cas),
                dat=str(self.dat),
                surface="fluid",
                quantity="surface-flux",
            )
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["error_code"], "surface_not_face_zone")
        self.assertEqual(out["details"]["zone"]["kind"], "cell")

    async def test_surface_flux_requires_a_verified_cleanup(self):
        payload = json.loads(json.dumps(_DPF_FLUX_OK))
        payload["cleanup"] = {"ok": False, "shutdown_called": False}
        with patch.dict(
            os.environ,
            _clean_env(
                **{DPF_INTERPRETER_ENV: sys.executable, "AWP_ROOT242": str(self.root)}
            ),
            clear=True,
        ), patch(_RUN, return_value=_run(payload)):
            out = await dpf_probe_results_tool(
                None,
                cas=str(self.cas),
                dat=str(self.dat),
                surface="outlet",
                quantity="surface-flux",
            )
        self.assertEqual(out["error_code"], "cleanup_failed")


class WorkbenchStatusToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    async def test_success_reports_versions_and_cleanup(self):
        with patch.dict(
            os.environ, _clean_env(**{WORKBENCH_INTERPRETER_ENV: sys.executable}), clear=True
        ), patch(_RUN, return_value=_run(_WORKBENCH_OK)) as runner:
            out = await workbench_status_tool(None)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["server_version_property"], 242)
        self.assertEqual(out["framework_version"], "24.2")
        self.assertTrue(out["cleanup"]["ok"])
        self.assertFalse(out["cleanup"]["pid_alive_after_exit"])
        self.assertEqual(runner.call_args.args[0][0], sys.executable)

    async def test_missing_env_is_fail_closed(self):
        with patch.dict(os.environ, _clean_env(), clear=True), patch(_RUN) as runner:
            out = await workbench_status_tool(None)
        self.assertEqual(out["error_code"], "environment_not_configured")
        self.assertIn(WORKBENCH_INTERPRETER_ENV, out["message"])
        runner.assert_not_called()

    async def test_missing_interpreter_is_reported(self):
        with patch.dict(
            os.environ,
            _clean_env(**{WORKBENCH_INTERPRETER_ENV: str(self.root / "nope.exe")}),
            clear=True,
        ), patch(_RUN) as runner:
            out = await workbench_status_tool(None)
        self.assertEqual(out["error_code"], "interpreter_missing")
        runner.assert_not_called()

    async def test_launch_failure_is_script_failed_with_stderr_tail(self):
        with patch.dict(
            os.environ, _clean_env(**{WORKBENCH_INTERPRETER_ENV: sys.executable}), clear=True
        ), patch(
            _RUN,
            return_value=ScriptRun(
                returncode=1,
                stdout="",
                stderr="Exception: Failed to launch Ansys Workbench service.\n",
            ),
        ):
            out = await workbench_status_tool(None)
        self.assertEqual(out["error_code"], "script_failed")
        self.assertIn("Failed to launch", out["stderr_tail"])

    async def test_child_launch_error_payload_is_forwarded(self):
        payload = json.loads(json.dumps(_WORKBENCH_OK))
        payload["launched"] = False
        payload["error"] = {
            "code": "script_failed",
            "message": "Failed to launch Ansys Workbench service.",
            "traceback": "Traceback ...",
        }
        with patch.dict(
            os.environ, _clean_env(**{WORKBENCH_INTERPRETER_ENV: sys.executable}), clear=True
        ), patch(_RUN, return_value=_run(payload)):
            out = await workbench_status_tool(None)
        self.assertEqual(out["error_code"], "script_failed")
        self.assertIn("Workbench", out["message"])

    async def test_unverified_cleanup_is_an_error(self):
        payload = json.loads(json.dumps(_WORKBENCH_OK))
        payload["cleanup"]["ok"] = False
        payload["cleanup"]["pid_alive_after_exit"] = True
        with patch.dict(
            os.environ, _clean_env(**{WORKBENCH_INTERPRETER_ENV: sys.executable}), clear=True
        ), patch(_RUN, return_value=_run(payload)):
            out = await workbench_status_tool(None)
        self.assertEqual(out["error_code"], "cleanup_failed")
        self.assertTrue(out["cleanup"]["pid_alive_after_exit"])

    async def test_malformed_child_json_is_reported(self):
        with patch.dict(
            os.environ, _clean_env(**{WORKBENCH_INTERPRETER_ENV: sys.executable}), clear=True
        ), patch(
            _RUN, return_value=ScriptRun(returncode=0, stdout="no result here", stderr="")
        ):
            out = await workbench_status_tool(None)
        self.assertEqual(out["error_code"], "result_parse_failed")

    async def test_omitting_out_dir_writes_nothing(self):
        with patch.dict(
            os.environ, _clean_env(**{WORKBENCH_INTERPRETER_ENV: sys.executable}), clear=True
        ), patch(_RUN, return_value=_run(_WORKBENCH_OK)), patch.object(
            Path, "mkdir"
        ) as mkdir:
            out = await workbench_status_tool(None)
        self.assertEqual(out["status"], "ok")
        mkdir.assert_not_called()
        self.assertNotIn("report_path", out)


class RenderXyPlotToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    async def test_success_verifies_the_written_png(self):
        png = self.root / "series.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n")
        with patch.dict(os.environ, _clean_env(), clear=True), patch(
            _RUN, return_value=_run(_PLOT_OK)
        ) as runner:
            out = await render_xy_plot_tool(
                None, x=[0.0, 1.0, 2.0], y=[0.0, 1.0, 2.0], out_png=str(png)
            )
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["bytes"], 8)
        self.assertEqual(out["width"], 720)
        self.assertEqual(out["x_limits"], [-0.3, 2.3])
        self.assertEqual(out["backend"], "Agg")
        # No plot interpreter env var -> the project interpreter is used.
        argv, stdin_payload = runner.call_args.args
        self.assertEqual(argv[0], sys.executable)
        worker_file = Path(argv[1])
        self.assertEqual(worker_file.name, "plot_runner.py")
        self.assertTrue(worker_file.is_file())
        self.assertIn("Agg", worker_file.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(stdin_payload)["out_png"], str(png))

    async def test_plot_interpreter_env_overrides_the_default(self):
        png = self.root / "series.png"
        png.write_bytes(b"\x89PNG")
        with patch.dict(
            os.environ, _clean_env(**{PLOT_INTERPRETER_ENV: sys.executable}), clear=True
        ), patch(_RUN, return_value=_run(_PLOT_OK)) as runner:
            await render_xy_plot_tool(
                None, x=[0.0, 1.0], y=[0.0, 1.0], out_png=str(png)
            )
        self.assertEqual(runner.call_args.args[0][0], sys.executable)

    async def test_mismatched_lengths_never_reach_the_subprocess(self):
        with patch.dict(os.environ, _clean_env(), clear=True), patch(_RUN) as runner:
            out = await render_xy_plot_tool(
                None, x=[0.0, 1.0], y=[0.0], out_png=str(self.root / "a.png")
            )
        self.assertEqual(out["error_code"], "invalid_arguments")
        runner.assert_not_called()

    async def test_non_finite_values_are_rejected(self):
        with patch.dict(os.environ, _clean_env(), clear=True), patch(_RUN) as runner:
            out = await render_xy_plot_tool(
                None,
                x=[0.0, float("nan")],
                y=[0.0, 1.0],
                out_png=str(self.root / "a.png"),
            )
        self.assertEqual(out["error_code"], "invalid_arguments")
        runner.assert_not_called()

    async def test_non_png_target_is_rejected(self):
        with patch.dict(os.environ, _clean_env(), clear=True), patch(_RUN) as runner:
            out = await render_xy_plot_tool(
                None, x=[0.0, 1.0], y=[0.0, 1.0], out_png=str(self.root / "a.txt")
            )
        self.assertEqual(out["error_code"], "invalid_arguments")
        runner.assert_not_called()

    async def test_missing_png_after_success_is_reported(self):
        with patch.dict(os.environ, _clean_env(), clear=True), patch(
            _RUN, return_value=_run(_PLOT_OK)
        ):
            out = await render_xy_plot_tool(
                None,
                x=[0.0, 1.0, 2.0],
                y=[0.0, 1.0, 2.0],
                out_png=str(self.root / "never_written.png"),
            )
        self.assertEqual(out["error_code"], "output_missing")

    async def test_non_zero_exit_surfaces_the_stderr_tail(self):
        with patch.dict(os.environ, _clean_env(), clear=True), patch(
            _RUN,
            return_value=ScriptRun(returncode=1, stdout="", stderr="ImportError: matplotlib"),
        ):
            out = await render_xy_plot_tool(
                None,
                x=[0.0, 1.0],
                y=[0.0, 1.0],
                out_png=str(self.root / "series.png"),
            )
        self.assertEqual(out["error_code"], "script_failed")
        self.assertIn("matplotlib", out["stderr_tail"])

    async def test_series_custom_csv_columns_and_histogram_without_x(self):
        csv_path = self.root / "profile.csv"
        csv_path.write_text("arc_m,vel_ms\n0.0,1.0\n0.5,2.5\n1.0,1.5\n", encoding="utf-8")
        png_line = self.root / "custom.png"
        png_line.write_bytes(b"\x89PNG\r\n\x1a\n")
        payload_line = {
            **_PLOT_OK,
            "mode": "series",
            "series": [{"source": str(csv_path), "label": "centerline", "kind": "line", "x_col": "arc_m", "y_col": "vel_ms"}],
        }
        with patch.dict(os.environ, _clean_env(), clear=True), patch(
            _RUN, return_value=_run(payload_line)
        ) as runner:
            out = await render_xy_plot_tool(
                None,
                out_png=str(png_line),
                xlabel="arc",
                ylabel="vel",
                x_units="m",
                y_units="m/s",
                series=[{
                    "source": str(csv_path),
                    "label": "centerline",
                    "kind": "line",
                    "x_col": "arc_m",
                    "y_col": "vel_ms",
                }],
            )
        self.assertEqual(out["status"], "ok", out)
        sent = json.loads(runner.call_args.args[1])
        self.assertEqual(sent["series"][0]["x"], [0.0, 0.5, 1.0])
        self.assertEqual(sent["series"][0]["y"], [1.0, 2.5, 1.5])
        self.assertEqual(sent["series"][0]["x_col"], "arc_m")
        self.assertEqual(sent["series"][0]["y_col"], "vel_ms")

        png_hist = self.root / "hist.png"
        png_hist.write_bytes(b"\x89PNG\r\n\x1a\n")
        payload_hist = {**_PLOT_OK, "mode": "series", "series": [{"source": str(csv_path), "label": "hist", "kind": "histogram"}]}
        with patch.dict(os.environ, _clean_env(), clear=True), patch(
            _RUN, return_value=_run(payload_hist)
        ) as runner_hist:
            out_h = await render_xy_plot_tool(
                None,
                out_png=str(png_hist),
                xlabel="vel",
                ylabel="count",
                y_units="1",
                series=[{
                    "source": str(csv_path),
                    "label": "hist",
                    "kind": "histogram",
                    "y_col": "vel_ms",
                    "bins": 3,
                }],
            )
        self.assertEqual(out_h["status"], "ok", out_h)
        sent_h = json.loads(runner_hist.call_args.args[1])
        self.assertEqual(sent_h["series"][0]["x"], [])
        self.assertEqual(sent_h["series"][0]["y"], [1.0, 2.5, 1.5])


class ParseChildResultTests(unittest.TestCase):
    def test_missing_marker_is_parse_failure(self):
        payload, error = parse_child_result("plain output")
        self.assertIsNone(payload)
        assert error is not None
        self.assertEqual(error["error_code"], "result_parse_failed")

    def test_noise_before_and_after_the_marker_is_tolerated(self):
        stdout = "banner\n" + RESULT_MARKER + '{"status": "ok"}\ntrailing noise\n'
        payload, error = parse_child_result(stdout)
        self.assertIsNone(error)
        self.assertEqual(payload, {"status": "ok"})


class RunScriptTests(unittest.TestCase):
    def test_timeout_is_flagged(self):
        import subprocess as real_subprocess

        with patch(
            "pyfluent_mcp_compat._adapter_base.subprocess.run",
            side_effect=real_subprocess.TimeoutExpired(cmd="python", timeout=1),
        ):
            run = run_script([sys.executable, "-"], "print(1)", timeout=1)
        self.assertTrue(run.timed_out)
        self.assertLess(run.returncode, 0)

    def test_os_error_becomes_a_failed_run(self):
        with patch(
            "pyfluent_mcp_compat._adapter_base.subprocess.run",
            side_effect=OSError("WinError 193 not a valid Win32 application"),
        ):
            run = run_script([sys.executable, "-"], "print(1)", timeout=5)
        self.assertFalse(run.timed_out)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("WinError 193", run.stderr)


class RegistrationTests(unittest.TestCase):
    def test_peripheral_tools_are_registered_without_a_live_session(self):
        tools = {tool.spec.name: tool for tool in companion_domain_tools()}
        for name in (
            "dpf_probe_results",
            "workbench_status",
            "render_xy_plot",
            "render_case_figure",
            "audit_mesh_h5",
            "convert_operating_point",
            "audit_step_geometry",
            "physics_oracle_check",
            "query_pitfalls",
            "preflight_resources",
            "autopilot_evaluate",
            "audit_monitor_out",
            "validate_vs_field",
            "audit_yplus_distribution",
            "compute_gci_sensitivity",
            "audit_figure_vision",
            "cfd_preflight",
            "cfd_audit_run",
            "cfd_audit_figure",
            "search_api",
            "inspect_saved_case",
            "create_run",
            "request_permission_grant",
            "approve_gate",
            "revoke_grant",
            "promote_round",
            "evaluate_recovery",
            "list_artifacts",
            "show_artifact",
            "export_artifact",
        ):
            self.assertIn(name, tools)
            self.assertFalse(tools[name].requires_live_session)
        self.assertEqual(
            set(tools),
            {
                "compatibility_report",
                "compare_files",
                "compute_surface_integral",
                "compute_boundary_flux",
                "compute_flux_balance",
                "dpf_probe_results",
                "workbench_status",
                "render_xy_plot",
                "render_case_figure",
                "audit_mesh_h5",
                "convert_operating_point",
                "audit_step_geometry",
                "physics_oracle_check",
                "query_pitfalls",
                "preflight_resources",
                "autopilot_evaluate",
                "audit_monitor_out",
                "validate_vs_field",
                "audit_yplus_distribution",
                "compute_gci_sensitivity",
                "audit_figure_vision",
                "cfd_preflight",
                "cfd_audit_run",
                "cfd_audit_figure",
                "search_api",
                "settings_outline",
                "set_exposure_level",
                "get_field_data",
                "compute_field_reduction",
                "get_monitors",
                "interrupt_solver",
                "inspect_saved_case",
                "case_snapshot",
                "journal_control",
                "resilient_control",
                "meshing_status",
                "switch_to_solver",
                "describe_parametric_study",
                "create_run",
                "request_permission_grant",
                "approve_gate",
                "revoke_grant",
                "promote_round",
                "evaluate_recovery",
                "list_artifacts",
                "show_artifact",
                "export_artifact",
            },
        )


if __name__ == "__main__":
    unittest.main()
