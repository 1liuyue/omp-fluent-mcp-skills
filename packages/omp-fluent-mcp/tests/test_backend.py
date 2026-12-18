import asyncio
import threading
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from ansys.fluent.mcp.common.errors import BackendUnavailableError
from ansys.fluent.mcp.solve.backends.pyfluent import PyFluentBackend

ROOT = Path(__file__).resolve().parents[3]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from omp_platform.checks.init_run import init_run  # noqa: E402
from pyfluent_mcp_compat.backend import CompatPyFluentBackend, _merge_transcript_capture
from pyfluent_mcp_compat.contracts import contract_violations
from pyfluent_mcp_compat.operations import OperationInProgressError


class CatalogBackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_unlabeled_merged_catalog_is_fail_closed_by_default(self):
        backend = CompatPyFluentBackend()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OMP_PYFLUENT_ENABLE_MERGED_CATALOG", None)
            with patch.object(PyFluentBackend, "find_api", new=AsyncMock()) as parent:
                with self.assertRaisesRegex(BackendUnavailableError, "live probes"):
                    await backend.find_api("pressure outlet")
                parent.assert_not_awaited()

    async def test_memory_error_opens_catalog_circuit(self):
        backend = CompatPyFluentBackend()
        with patch.dict(os.environ, {"OMP_PYFLUENT_ENABLE_MERGED_CATALOG": "1"}):
            with patch.object(
                PyFluentBackend,
                "find_api",
                new=AsyncMock(side_effect=MemoryError("catalog")),
            ) as parent:
                with self.assertRaisesRegex(BackendUnavailableError, "memory"):
                    await backend.find_api("pressure outlet")
                with self.assertRaisesRegex(BackendUnavailableError, "disabled"):
                    await backend.find_api("velocity inlet")
                self.assertEqual(parent.await_count, 1)

    async def test_matching_external_catalog_is_enabled_without_merged_override(self):
        backend = CompatPyFluentBackend()
        backend._solver = unittest.mock.Mock()
        backend._solver.get_fluent_version.return_value = "Ansys Fluent 2024 R2"
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "api_objects.json"
            catalog.write_text('{"api_objects":[]}', encoding="utf-8")
            with patch.dict(
                os.environ,
                {
                    "FLUIDS_MCP_API_OBJECTS_PATH": str(catalog),
                    "OMP_PYFLUENT_CATALOG_VERSION": "242",
                },
                clear=False,
            ):
                os.environ.pop("OMP_PYFLUENT_ENABLE_MERGED_CATALOG", None)
                with patch.object(
                    PyFluentBackend,
                    "find_api",
                    new=AsyncMock(return_value=[{"path": "setup.models.energy"}]),
                ):
                    hits = await backend.find_api("energy")

        self.assertEqual(hits[0]["path"], "setup.models.energy")
        self.assertEqual(
            hits[0]["grounding"]["mode"], "catalog-with-live-confirmation"
        )


class RuntimeCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_fields_falls_back_to_core_043_field_data_facade(self):
        backend = CompatPyFluentBackend()
        backend._solver = Mock()
        backend._solver.fields.field_data.scalar_fields.return_value = [
            "pressure",
            "temperature",
        ]
        backend._solver.fields.field_data.vector_fields.return_value = ["velocity"]

        with patch.object(
            PyFluentBackend,
            "list_fields",
            new=AsyncMock(return_value={"fields": [], "scope": "any"}),
        ):
            result = await backend.list_fields()

        self.assertEqual(
            result,
            {
                "fields": ["pressure", "temperature", "velocity"],
                "total": 3,
                "truncated": False,
                "complete": True,
                "source": "fields.field_data",
                "scope": "any",
                "errors": [],
            },
        )

    async def test_list_fields_reports_total_and_truncated_over_limit(self):
        backend = CompatPyFluentBackend()
        backend._solver = Mock()
        all_names = [f"field_{index:03d}" for index in range(250)]
        backend._solver.fields.field_data.scalar_fields.return_value = all_names
        backend._solver.fields.field_data.vector_fields.return_value = []

        with patch.object(
            PyFluentBackend,
            "list_fields",
            new=AsyncMock(return_value={"fields": [], "scope": "any"}),
        ):
            result = await backend.list_fields()

        self.assertEqual(result["fields"], sorted(all_names)[:200])
        self.assertEqual(result["total"], 250)
        self.assertTrue(result["truncated"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["errors"], [])

    async def test_list_fields_reports_partial_when_one_getter_fails(self):
        backend = CompatPyFluentBackend()
        backend._solver = Mock()
        backend._solver.fields.field_data.scalar_fields.side_effect = RuntimeError(
            "scalar down"
        )
        backend._solver.fields.field_data.vector_fields.return_value = ["velocity"]

        with patch.object(
            PyFluentBackend,
            "list_fields",
            new=AsyncMock(return_value={"fields": [], "scope": "any"}),
        ):
            result = await backend.list_fields()

        self.assertEqual(result["fields"], ["velocity"])
        self.assertEqual(result["total"], 1)
        self.assertFalse(result["truncated"])
        self.assertFalse(result["complete"])
        self.assertEqual(
            result["errors"],
            [
                {
                    "getter": "scalar_fields",
                    "error_code": "field_getter_failed",
                    "error_class": "probe",
                    "error": "RuntimeError: scalar down",
                }
            ],
        )

    async def test_list_fields_all_getters_failed_is_not_a_complete_empty_set(self):
        backend = CompatPyFluentBackend()
        backend._solver = Mock()
        backend._solver.fields.field_data.scalar_fields.side_effect = ValueError("boom")
        backend._solver.fields.field_data.vector_fields = None

        with patch.object(
            PyFluentBackend,
            "list_fields",
            new=AsyncMock(return_value={"fields": [], "scope": "any"}),
        ):
            result = await backend.list_fields()

        self.assertEqual(result["fields"], [])
        self.assertEqual(result["total"], 0)
        self.assertFalse(result["truncated"])
        self.assertFalse(result["complete"])
        self.assertEqual(
            {error["getter"] for error in result["errors"]},
            {"scalar_fields", "vector_fields"},
        )
        self.assertEqual(
            {error["error_code"] for error in result["errors"]},
            {"field_getter_failed", "field_getter_unavailable"},
        )

    async def test_list_fields_does_not_treat_an_undeclared_upstream_list_as_complete(self):
        backend = CompatPyFluentBackend()
        with patch.object(
            PyFluentBackend,
            "list_fields",
            new=AsyncMock(return_value={"fields": ["pressure"], "scope": "any"}),
        ):
            result = await backend.list_fields()
        self.assertEqual(result["fields"], ["pressure"])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["truncated"])
        self.assertEqual(result["completeness"], "not-declared-by-upstream")

    async def test_targeted_context_isolates_an_inactive_path(self):
        backend = CompatPyFluentBackend()

        async def parent_context(*, paths_to_check, **_kwargs):
            path = paths_to_check[0]
            if path == "solution.run_calculation":
                raise RuntimeError("object is inactive")
            return {
                "active_status": {path: True},
                "state_values": {path: 7},
            }

        with patch.object(
            PyFluentBackend,
            "get_targeted_context",
            new=AsyncMock(side_effect=parent_context),
        ):
            result = await backend.get_targeted_context(
                paths_to_check=[
                    "solution.run_calculation",
                    "mesh.check_verbosity",
                ]
            )

        self.assertEqual(
            result["active_status"],
            {
                "solution.run_calculation": None,
                "mesh.check_verbosity": True,
            },
        )
        self.assertEqual(
            result["path_errors"]["solution.run_calculation"]["error_code"],
            "path_probe_failed",
        )
        self.assertEqual(
            result["path_errors"]["solution.run_calculation"]["error_class"],
            "probe",
        )
        self.assertIsNone(result["path_errors"]["solution.run_calculation"]["exists"])
        self.assertIsNone(result["path_errors"]["solution.run_calculation"]["is_active"])
        self.assertEqual(result["state_values"], {"mesh.check_verbosity": 7})
        self.assertIn("solution.run_calculation", result["path_errors"])

    async def test_targeted_context_isolates_a_single_failing_path(self):
        backend = CompatPyFluentBackend()
        with patch.object(
            PyFluentBackend,
            "get_targeted_context",
            new=AsyncMock(side_effect=RuntimeError("object is inactive")),
        ):
            result = await backend.get_targeted_context(
                paths_to_check=["solution.run_calculation"]
            )

        self.assertEqual(
            result["active_status"], {"solution.run_calculation": None}
        )
        error = result["path_errors"]["solution.run_calculation"]
        self.assertEqual(error["error_code"], "path_probe_failed")
        self.assertEqual(error["error_class"], "probe")
        self.assertIsNone(error["exists"])
        self.assertIsNone(error["is_active"])

    async def test_probe_path_isolates_a_failing_probe(self):
        backend = CompatPyFluentBackend()

        async def parent_probe(paths):
            path = paths[0]
            if path == "solution.run_calculation":
                raise RuntimeError("object is inactive")
            return {
                path: {
                    "exists": True,
                    "is_active": True,
                    "is_user_creatable": False,
                    "kind": "leaf",
                }
            }

        with patch.object(
            PyFluentBackend,
            "probe_path",
            new=AsyncMock(side_effect=parent_probe),
        ):
            result = await backend.probe_path(
                ["solution.run_calculation", "mesh.check_verbosity"]
            )

        self.assertEqual(
            result["solution.run_calculation"],
            {
                "exists": None,
                "is_active": None,
                "is_user_creatable": None,
                "kind": "unknown",
                "error_code": "path_probe_failed",
                "error_class": "probe",
                "error": "RuntimeError: object is inactive",
            },
        )
        self.assertTrue(result["mesh.check_verbosity"]["is_active"])

    async def test_probe_path_reports_unknown_facts_on_probe_failure(self):
        backend = CompatPyFluentBackend()
        with patch.object(
            PyFluentBackend,
            "probe_path",
            new=AsyncMock(side_effect=ValueError("probe exploded")),
        ):
            result = await backend.probe_path(["mesh.check_verbosity"])

        facts = result["mesh.check_verbosity"]
        self.assertIsNone(facts["exists"])
        self.assertIsNone(facts["is_active"])
        self.assertIsNone(facts["is_user_creatable"])
        self.assertEqual(facts["kind"], "unknown")
        self.assertEqual(facts["error_code"], "path_probe_failed")
        self.assertEqual(facts["error"], "ValueError: probe exploded")

    async def test_validate_code_accepts_state_operation_on_known_path(self):
        backend = CompatPyFluentBackend()
        rejected = Mock(
            status="error",
            error_code="unknown_settings_path",
            message=(
                "unknown settings path "
                "'mesh.check_verbosity.set_state'"
            ),
            warnings=[],
        )
        accepted = Mock(status="ok", error_code=None, message="valid", warnings=[])

        with patch.object(
            PyFluentBackend,
            "validate_code",
            new=AsyncMock(side_effect=[rejected, accepted]),
        ) as parent:
            result = await backend.validate_code(
                "solver.settings.mesh.check_verbosity.set_state(1)"
            )

        self.assertEqual(result.status, "ok")
        self.assertEqual(
            parent.await_args_list[1].args[0],
            "solver.settings.mesh.check_verbosity",
        )

    async def test_validate_code_accepts_live_dynamic_named_object_path(self):
        backend = CompatPyFluentBackend()
        backend._solver = Mock()
        backend._solver.is_active.return_value = True
        rejected = Mock(
            status="error",
            error_code="unknown_settings_path",
            message=(
                "unknown settings path "
                "'setup.boundary_conditions.velocity_inlet.momentum."
                "velocity_magnitude.value'"
            ),
            warnings=[],
        )
        code = (
            'solver.settings.setup.boundary_conditions.velocity_inlet'
            '["cold-inlet"].momentum.velocity_magnitude.value = 0.4'
        )
        live_path = (
            'setup.boundary_conditions.velocity_inlet["cold-inlet"].'
            "momentum.velocity_magnitude.value"
        )
        parent_path = live_path.removesuffix(".value")

        with (
            patch.object(
                PyFluentBackend,
                "validate_code",
                new=AsyncMock(return_value=rejected),
            ),
            patch.object(
                backend,
                "probe_path",
                new=AsyncMock(
                    side_effect=[
                        {live_path: {"exists": False, "kind": "missing"}},
                        {
                            parent_path: {
                                "exists": True,
                                "is_active": True,
                                "kind": "leaf",
                            }
                        },
                    ]
                ),
            ) as probe,
        ):
            result = await backend.validate_code(code)

        self.assertEqual(result.status, "ok")
        self.assertEqual(
            probe.await_args_list,
            [
                unittest.mock.call([live_path]),
                unittest.mock.call([parent_path]),
            ],
        )

    async def test_validate_code_stays_blocked_when_probe_fails(self):
        backend = CompatPyFluentBackend()
        backend._solver = Mock()
        backend._solver.is_active.return_value = True
        rejected = Mock(
            status="error",
            error_code="unknown_settings_path",
            message=(
                "unknown settings path "
                "'setup.boundary_conditions.velocity_inlet[\"cold-inlet\"]'"
            ),
            warnings=[],
        )
        live_path = 'setup.boundary_conditions.velocity_inlet["cold-inlet"]'
        code = f"solver.settings.{live_path} = 1"

        with (
            patch.object(
                PyFluentBackend,
                "validate_code",
                new=AsyncMock(return_value=rejected),
            ),
            patch.object(
                PyFluentBackend,
                "probe_path",
                new=AsyncMock(side_effect=RuntimeError("probe exploded")),
            ) as probe,
        ):
            result = await backend.validate_code(code)

        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_code, "unknown_settings_path")
        probe.assert_awaited_once_with([live_path])

    async def test_validate_code_blocks_value_path_when_probe_fails(self):
        backend = CompatPyFluentBackend()
        backend._solver = Mock()
        backend._solver.is_active.return_value = True
        rejected = Mock(
            status="error",
            error_code="unknown_settings_path",
            message=(
                "unknown settings path "
                "'setup.boundary_conditions.velocity_inlet.momentum."
                "velocity_magnitude.value'"
            ),
            warnings=[],
        )
        code = (
            'solver.settings.setup.boundary_conditions.velocity_inlet'
            '["cold-inlet"].momentum.velocity_magnitude.value = 0.4'
        )
        live_path = (
            'setup.boundary_conditions.velocity_inlet["cold-inlet"].'
            "momentum.velocity_magnitude.value"
        )
        parent_path = live_path.removesuffix(".value")
        healthy_parent = {
            parent_path: {
                "exists": True,
                "is_active": True,
                "is_user_creatable": False,
                "kind": "leaf",
            }
        }

        with (
            patch.object(
                PyFluentBackend,
                "validate_code",
                new=AsyncMock(return_value=rejected),
            ),
            patch.object(
                PyFluentBackend,
                "probe_path",
                new=AsyncMock(
                    side_effect=[RuntimeError("probe exploded"), healthy_parent]
                ),
            ) as probe,
        ):
            result = await backend.validate_code(code)

        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_code, "unknown_settings_path")
        # A failed probe is unknown, not a definitive miss: the parent
        # fallback must not run, so the code stays blocked.
        self.assertEqual(probe.await_args_list, [unittest.mock.call([live_path])])


class ProfileGateBackendTests(unittest.TestCase):
    def test_configured_manifest_without_ansys_root_fails_closed(self):
        backend = CompatPyFluentBackend()
        with patch.dict(
            os.environ,
            {"OMP_PYFLUENT_PROFILE_MANIFEST": "profile-manifest.json", "AWP_ROOT242": ""},
            clear=False,
        ):
            gate = backend._profile_gate()
        self.assertEqual(gate["error_code"], "profile_configuration_error")

    def test_connect_uses_the_manifest_root_when_awp_root_is_unset(self):
        backend = CompatPyFluentBackend()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "v242"
            root.mkdir()
            manifest = Path(directory) / "profile-manifest.json"
            manifest.write_text(
                json.dumps({"source": {"ansys_root": str(root)}}),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    os.environ,
                    {
                        "OMP_PYFLUENT_PROFILE_MANIFEST": str(manifest),
                        "AWP_ROOT242": "",
                    },
                    clear=False,
                ),
                patch(
                    "pyfluent_mcp_compat.backend.connect_gate",
                    return_value=None,
                ) as gate,
            ):
                result = backend._profile_gate()
        self.assertIsNone(result)
        self.assertEqual(gate.call_args.kwargs["ansys_root"], root)

    def test_connect_rejects_an_awp_root_that_differs_from_the_manifest(self):
        backend = CompatPyFluentBackend()
        with tempfile.TemporaryDirectory() as directory:
            bound = Path(directory) / "v242"
            other = Path(directory) / "other"
            bound.mkdir()
            other.mkdir()
            manifest = Path(directory) / "profile-manifest.json"
            manifest.write_text(
                json.dumps({"source": {"ansys_root": str(bound)}}),
                encoding="utf-8",
            )
            with (
                patch.dict(
                    os.environ,
                    {
                        "OMP_PYFLUENT_PROFILE_MANIFEST": str(manifest),
                        "AWP_ROOT242": str(other),
                    },
                    clear=False,
                ),
                patch("pyfluent_mcp_compat.backend.connect_gate") as gate,
            ):
                result = backend._profile_gate()
        self.assertEqual(result["error_code"], "ansys-root-profile-mismatch")
        gate.assert_not_called()



class _Connection:
    def __init__(self) -> None:
        self.connection_properties = Mock(ip="127.0.0.1", port=60473)


class _Solver:
    def __init__(self, connection: _Connection) -> None:
        self._fluent_connection = connection

    def is_active(self) -> bool:
        return self._fluent_connection is not None


class WatertightMeshingWorkflow:
    pass


class FaultTolerantMeshingWorkflow:
    pass


class _Meshing:
    def __init__(self) -> None:
        self._fluent_connection = _Connection()
        self._current_workflow = None
        self.factory_calls = 0

    def is_active(self) -> bool:
        return self._fluent_connection is not None

    def watertight(self, legacy: bool | None = None) -> WatertightMeshingWorkflow:
        self.factory_calls += 1
        self._current_workflow = WatertightMeshingWorkflow()
        return self._current_workflow

    def fault_tolerant(self, legacy: bool | None = None) -> FaultTolerantMeshingWorkflow:
        self.factory_calls += 1
        self._current_workflow = FaultTolerantMeshingWorkflow()
        return self._current_workflow

    def switch_to_solver(self) -> _Solver:
        connection = self._fluent_connection
        self._fluent_connection = None
        return _Solver(connection)


class SessionHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_workflow_is_reused_and_switch_adopts_the_solver(self):
        backend = CompatPyFluentBackend()
        meshing = _Meshing()
        backend._solver = meshing

        opened = await backend.run_code("session.watertight()")
        again = await backend.run_code("session.watertight()")
        reused = await backend.run_code("session.watertight(legacy=False)")
        private = await backend.run_code("session._watertight_workflow(legacy=False)")
        switched = await backend.run_code("session.switch_to_solver()")

        self.assertEqual(opened.status, "ok")
        self.assertEqual(again.status, "ok")
        self.assertEqual(meshing.factory_calls, 1)
        self.assertTrue(any("open workflow" in item for item in again.warnings))
        self.assertEqual(reused.error_code, "workflow_reuse_arguments")
        self.assertEqual(private.error_code, "workflow_reuse_arguments")
        self.assertEqual(meshing.factory_calls, 1)
        self.assertEqual(switched.status, "ok")
        self.assertIsInstance(backend._solver, _Solver)
        self.assertEqual(backend._retired_solvers, [])
        self.assertTrue(backend.is_connected())
        self.assertEqual(backend.session_kind, "solver_session")
        self.assertEqual(backend.endpoint, "pyfluent://127.0.0.1:60473")
        finished = backend.status("solve")
        self.assertTrue(
            any(
                "operation=run_code" in item and "state=finished" in item and "status=ok" in item
                for item in finished.notes
            )
        )

    async def test_running_connect_is_visible_while_disconnected(self):
        backend = CompatPyFluentBackend()

        async def connect_upstream(*args, **kwargs):
            status = backend.status("solve")
            self.assertFalse(status.connected)
            self.assertTrue(any(note.startswith("operation=connect state=running started=") for note in status.notes))
            async with backend._lock:
                await asyncio.create_task(backend._run_thread(lambda: None))
            return SimpleNamespace(status="ok")

        with patch.object(backend, "_profile_gate", return_value=None), patch.object(PyFluentBackend, "connect", new=connect_upstream):
            self.assertEqual((await backend.connect()).status, "ok")

    async def test_session_status_advertises_the_tool_inventory(self):
        backend = CompatPyFluentBackend()
        from ansys.fluent.mcp.common.models import CapabilityInfo

        backend._tool_inventory = [
            CapabilityInfo(name="compute_boundary_flux", description="d", requires_connection=False),
            CapabilityInfo(name="get_state", description="d", requires_connection=True),
        ]
        status = backend.status("solve")
        self.assertEqual(
            [item.name for item in status.capabilities],
            ["compute_boundary_flux", "get_state"],
        )
        self.assertFalse(status.capabilities[0].requires_connection)
        self.assertTrue(status.capabilities[1].requires_connection)

    async def test_session_status_keeps_the_upstream_capabilities_without_an_inventory(self):
        backend = CompatPyFluentBackend()
        status = backend.status("solve")
        self.assertEqual(list(status.capabilities), [])

    async def test_connect_records_the_finished_result(self):
        backend = CompatPyFluentBackend()
        result = Mock(status="ok", error_code=None, stdout="")
        with (
            patch.object(backend, "_profile_gate", return_value=None),
            patch.object(PyFluentBackend, "connect", new=AsyncMock(return_value=result)),
        ):
            returned = await backend.connect()
        self.assertIs(returned, result)
        notes = backend.status("solve").notes
        self.assertTrue(
            any(
                "operation=connect" in item and "state=finished" in item and "status=ok" in item
                for item in notes
            )
        )

    def test_detached_handle_is_named(self):
        backend = CompatPyFluentBackend()
        backend._solver = Mock()
        backend._solver._fluent_connection = None
        backend._solver.is_active.return_value = False
        notes = backend.status("solve").notes
        self.assertTrue(any(item.startswith("session_handle=detached") for item in notes))

    def test_public_argument_cache_is_rejected_and_raw_arguments_are_not(self):
        warned = contract_violations("task.arguments.set_state({'file_name': 'a.step'})")
        self.assertEqual(warned[0][0], "workflow_argument_cache")
        self.assertEqual(
            contract_violations("task._task.Arguments.set_state({'FileName': 'a.step'})"),
            [],
        )
        self.assertEqual(
            contract_violations("solver.settings.energy.set_state({'enabled': False})"),
            [],
        )

    def test_aliases_of_rejected_calls_are_rejected(self):
        assigned = contract_violations(
            "args = task.arguments()\nargs.set_state({'file_name': 'a.step'})"
        )
        self.assertEqual(assigned[0][0], "workflow_argument_cache")
        aliased = contract_violations(
            "fn = solver.settings.results.report.fluxes.mass_flow\n"
            "fn(boundaries=['inlet'])"
        )
        self.assertEqual(aliased[0][0], "flux_argument")

        bad = contract_violations(
            "solver.settings.results.report.fluxes.mass_flow(surface_names=['inlet'])"
        )
        self.assertEqual(bad[0][0], "flux_argument")
        self.assertEqual(
            contract_violations(
                "solver.settings.results.report.fluxes.mass_flow(zones=['inlet'])"
            ),
            [],
        )
        self.assertEqual(
            contract_violations(
                "solver.settings.results.report.surface_integrals.mass_flow_rate("
                "surface_names=['inlet'])"
            ),
            [],
        )

    async def test_validate_code_rejects_the_public_argument_cache(self):
        backend = CompatPyFluentBackend()
        result = await backend.validate_code(
            "session.arguments().set_state({'file_name': 'a.step'})"
        )
        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_code, "workflow_argument_cache")

    async def test_cancellation_keeps_the_real_upstream_worker_guarded(self):
        backend = CompatPyFluentBackend()
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()

        def work():
            loop.call_soon_threadsafe(entered.set)
            release.wait(5)

        async def upstream_run(*args, **kwargs):
            async with backend._lock:
                await backend._run_thread(work)

        with patch.object(PyFluentBackend, "run_code", new=upstream_run):
            task = asyncio.create_task(backend.run_code("print('worker')"))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertEqual((await backend.run_code("print('overlap')")).error_code,
                                 "operation_in_progress")
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertTrue(any("state=finished" in note and "error_code=CancelledError" in note
                            for note in backend.status("solve").notes))

    async def test_each_operation_keeps_its_own_receipt(self):
        backend = CompatPyFluentBackend()
        backend._solver = _Meshing()
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory).resolve() / "run"
            init_run(run_dir, mode="post-only", decision="operation receipt test")
            receipts_dir = run_dir / ".evidence" / "v1" / "receipts"
            with patch.object(backend, "_profile_gate", return_value=None), patch.object(PyFluentBackend, "connect", new=AsyncMock(return_value=SimpleNamespace(status="ok"))):
                await backend.connect(cwd=str(run_dir))
            await backend.run_code("print('first')")
            first = sorted(receipts_dir.glob("receipt-run_code-*.json"))
            self.assertEqual(len(first), 1)
            first_bytes = first[0].read_bytes()
            await backend.run_code("print('second')")
            receipts = sorted(receipts_dir.glob("receipt-run_code-*.json"))
            payloads = [json.loads(path.read_text(encoding="utf-8")) for path in receipts]
            self.assertIn(first[0], receipts)
            self.assertEqual(first[0].read_bytes(), first_bytes)
            self.assertEqual(len(receipts), 2)
            self.assertEqual({payload["tool"] for payload in payloads}, {"run_code"})
            self.assertEqual(sorted(payload["stdout"].strip() for payload in payloads), ["first", "second"])
            manifest = json.loads((run_dir / ".evidence" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {
                    payload["receipt_id"]: manifest["artifacts"][payload["receipt_id"]]["path"]
                    for payload in payloads
                },
                {
                    payload["receipt_id"]: f".evidence/v1/receipts/{payload['receipt_id']}.json"
                    for payload in payloads
                },
            )
            second = next(path for path in receipts if "second" in json.loads(path.read_text(encoding="utf-8"))["stdout"])
            notes = backend.status("solve").notes
            self.assertTrue(any(f"receipt={second}" in note for note in notes))


    async def test_unwrapped_switch_is_not_executed(self):
        class Slotted:
            __slots__ = ("_fluent_connection",)

            def __init__(self) -> None:
                self._fluent_connection = object()

            def switch_to_solver(self) -> None:
                raise AssertionError("switch was executed")

        backend = CompatPyFluentBackend()
        backend._solver = Slotted()
        result = await backend.run_code("session.switch_to_solver()")
        self.assertEqual(result.status, "error")

    async def test_failed_switch_marks_a_detached_handle_unusable(self):
        class FailedSwitch(_Meshing):
            def switch_to_solver(self) -> _Solver:
                self._fluent_connection = None
                raise RuntimeError("switch dropped the meshing connection")

        backend = CompatPyFluentBackend()
        backend._solver = FailedSwitch()
        result = await backend.run_code("session.switch_to_solver()")
        self.assertEqual(result.status, "error")
        status = backend.status("solve")
        self.assertFalse(status.connected)
        self.assertTrue(any(note.startswith("session_handle=detached") for note in status.notes))


    async def test_a_second_call_does_not_join_or_replace_the_running_operation(self):
        backend = CompatPyFluentBackend()
        backend._solver = _Meshing()
        entered, release = asyncio.Event(), asyncio.Event()

        async def upstream_run(*args, **kwargs):
            async with backend._lock:
                entered.set()
                await release.wait()
            return SimpleNamespace(status="ok", error_code=None, stdout="original")

        with patch.object(PyFluentBackend, "run_code", new=upstream_run):
            task = asyncio.create_task(backend.run_code("print('original')"))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                running = backend.status("solve").notes
                result = await asyncio.wait_for(backend.run_code("print('nope')"), timeout=2)
                self.assertEqual(result.error_code, "operation_in_progress")
                self.assertEqual((await backend.connect()).error_code, "operation_in_progress")
                self.assertEqual((await backend.solver_status())["error_code"], "operation_in_progress")
                with self.assertRaises(OperationInProgressError):
                    await backend.get_state(["setup"])
                with self.assertRaises(OperationInProgressError):
                    await backend.disconnect()
                rejected = await backend.validate_code("solver.settings.results.report.fluxes.mass_flow(surface_names=['inlet'])")
                self.assertEqual(rejected.error_code, "flux_argument")
                validated = await backend.validate_code("solver.settings.energy.enabled")
                self.assertTrue(any("live path probe skipped" in note for note in validated.warnings))
                self.assertEqual(backend.status("solve").notes, running)
            finally:
                release.set()
                completed = await task
        self.assertEqual(completed.stdout, "original")


    async def test_the_other_workflow_factory_is_refused(self):
        class FaultTolerantMeshing:
            pass

        class WatertightMeshing:
            pass

        backend = CompatPyFluentBackend()
        meshing = _Meshing()
        meshing._current_workflow = FaultTolerantMeshing()
        backend._solver = meshing
        conflict = await backend.run_code("session.watertight()")
        self.assertEqual(conflict.error_code, "workflow_conflict")
        self.assertEqual(meshing.factory_calls, 0)

        class TwoDimensionalMeshingWorkflow:
            pass

        meshing._current_workflow = TwoDimensionalMeshingWorkflow()
        dimensional = await backend.run_code("session.watertight()")
        created = await backend.run_code("session.create_workflow()")
        self.assertEqual(dimensional.error_code, "workflow_conflict")
        self.assertEqual(created.error_code, "workflow_conflict")
        self.assertEqual(meshing.factory_calls, 0)

        aliased = await backend.run_code("fn = session.fault_tolerant\nfn()")
        self.assertNotEqual(aliased.status, "ok")
        self.assertIn("session._current_workflow", aliased.message or aliased.stderr or "")
        self.assertEqual(meshing.factory_calls, 0)

    async def test_receipt_without_cwd_is_still_written(self):
        backend = CompatPyFluentBackend()
        backend._solver = _Meshing()
        result = await backend.run_code("print('temp-receipt')")
        self.assertEqual(result.status, "ok")
        note = next(item for item in backend.status("solve").notes if "receipt=" in item)
        path = Path(note.split("receipt=", 1)[1].split()[0])
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("temp-receipt", payload["stdout"])
        self.assertTrue(payload["ephemeral"])
        self.assertEqual(path.parent.name, f"omp-evidence-ephemeral-{os.getpid()}")


    async def test_validate_reports_the_contract_before_the_sandbox(self):
        backend = CompatPyFluentBackend()
        result = await backend.validate_code(
            "task.arguments.set_state({'file_name': 'a.step'})"
        )
        self.assertEqual(result.error_code, "workflow_argument_cache")

    async def test_a_refused_connect_does_not_move_the_receipt(self):
        backend = CompatPyFluentBackend()
        backend._solver = _Meshing()
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "original"
            refused = Path(directory) / "refused"
            for run_dir in (original, refused):
                init_run(run_dir, mode="post-only", decision="refused connect receipt test")
            with patch.object(backend, "_profile_gate", return_value=None), patch.object(PyFluentBackend, "connect", new=AsyncMock(return_value=SimpleNamespace(status="ok"))):
                await backend.connect(cwd=original)
            with patch.object(backend, "_profile_gate", return_value={"status": "error", "error_code": "profile_configuration_error", "message": "no"}):
                gated = await backend.connect(cwd=refused)
            self.assertEqual(gated.error_code, "profile_configuration_error")
            await backend.run_code("print('original cwd')")
            receipts = list((original / ".evidence" / "v1" / "receipts").glob("receipt-run_code-*.json"))
            self.assertEqual(len(receipts), 1)
            self.assertIn("original cwd", json.loads(receipts[0].read_text(encoding="utf-8"))["stdout"])
            self.assertEqual(list((refused / ".evidence" / "v1" / "receipts").iterdir()), [])

    async def test_an_exception_receipt_keeps_the_message(self):
        backend = CompatPyFluentBackend()
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="post-only", decision="exception receipt test")
            with patch.object(backend, "_profile_gate", return_value=None), patch.object(PyFluentBackend, "connect", new=AsyncMock(side_effect=RuntimeError("solver dropped"))):
                with self.assertRaisesRegex(RuntimeError, "solver dropped"):
                    await backend.connect(cwd=run_dir)
            receipt = next((run_dir / ".evidence" / "v1" / "receipts").glob("receipt-connect-*.json"))
            payload = json.loads(receipt.read_text(encoding="utf-8"))
        self.assertEqual(payload["error_code"], "RuntimeError")
        self.assertIn("solver dropped", payload["stderr"])


class TranscriptFenceTests(unittest.TestCase):
    def test_merge_transcript_capture_handles_prefix_empty_complete_and_overlap(self):
        header_and_rows = (
            "                  Mass Flow Rate               [kg/s]\n"
            "-------------------------------- --------------------\n"
            "                           inlet            795.05656\n"
            "                          outlet           -795.05674\n"
            "                ---------------- --------------------\n"
        )
        net_line = "                             Net       -0.00017130443\n"
        full = header_and_rows + net_line

        # 1. Truncated prefix -> replaced cleanly with full capture, no duplicates
        merged_prefix = _merge_transcript_capture(header_and_rows, full)
        self.assertEqual(merged_prefix, full)
        self.assertEqual(merged_prefix.count("inlet"), 1)
        self.assertEqual(merged_prefix.count("Net"), 1)

        # 2. Empty stdout -> returns captured
        self.assertEqual(_merge_transcript_capture("   \n", full), full)

        # 3. Already complete stdout -> kept verbatim
        self.assertEqual(_merge_transcript_capture(full, full), full)

        # 4. Partial line overlap -> splices missing tail without repeating overlapping rows
        partial_stdout = "Note: prefix\n" + header_and_rows
        partial_capture = (
            "                          outlet           -795.05674\n"
            "                ---------------- --------------------\n"
            + net_line
        )
        spliced = _merge_transcript_capture(partial_stdout, partial_capture)
        self.assertIn("Note: prefix", spliced)
        self.assertIn("Net       -0.00017130443", spliced)
        self.assertEqual(spliced.count("outlet"), 1)


class AsyncTranscriptFenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_code_flushes_late_net_row_before_writing_receipt(self):
        class FakeTranscript:
            def __init__(self) -> None:
                self.callbacks: dict[str, object] = {}
                self._seq = 0

            def is_streaming(self) -> bool:
                return True

            def register_callback(self, callback, *args, **kwargs) -> str:
                del args, kwargs
                self._seq += 1
                cb_id = f"cb-{self._seq}"
                self.callbacks[cb_id] = callback
                return cb_id

            def unregister_callback(self, callback_id: str) -> None:
                self.callbacks.pop(callback_id, None)

            def emit(self, text: str) -> None:
                for cb in list(self.callbacks.values()):
                    cb(text)

        class FakeScheme:
            def __init__(self, transcript: FakeTranscript) -> None:
                self._transcript = transcript

            def eval(self, expr: str) -> bool:
                marker = expr.split('"', 2)[1]
                self._transcript.emit("                             Net       -0.00017130443\n")
                self._transcript.emit(f"{marker}\n")
                return True

        transcript = FakeTranscript()
        solver = _Solver(object())
        solver.transcript = transcript
        solver.scheme = FakeScheme(transcript)

        truncated_stdout = (
            "                  Mass Flow Rate               [kg/s]\n"
            "-------------------------------- --------------------\n"
            "                           inlet            795.05656\n"
            "                          outlet           -795.05674\n"
            "                ---------------- --------------------\n"
        )

        async def fake_run_code(self_backend, code: str, *, namespace=None, filename="<ansys-fluent-mcp>"):
            del self_backend, code, namespace, filename
            transcript.emit(truncated_stdout)
            return SimpleNamespace(status="ok", stdout=truncated_stdout, stderr="", error_code=None, warnings=[])

        backend = CompatPyFluentBackend()
        backend._solver = solver
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="post-only", decision="transcript fence receipt test")
            with (
                patch.object(backend, "_profile_gate", return_value=None),
                patch.object(PyFluentBackend, "connect", new=AsyncMock(return_value=SimpleNamespace(status="ok"))),
                patch.object(PyFluentBackend, "run_code", new=fake_run_code),
            ):
                await backend.connect(cwd=run_dir)
                result = await backend.run_code(
                    "solver.settings.results.report.fluxes.mass_flow(zones=['inlet', 'outlet'], write_to_file=False)"
                )
            receipt = next((run_dir / ".evidence" / "v1" / "receipts").glob("receipt-run_code-*.json"))
            payload = json.loads(receipt.read_text(encoding="utf-8"))

        self.assertEqual(result.status, "ok")
        self.assertIn("Net       -0.00017130443", result.stdout)
        self.assertNotIn("__OMP_TRANSCRIPT_FENCE_", result.stdout)
        self.assertEqual(result.stdout.count("inlet"), 1)
        self.assertEqual(result.stdout.count("outlet"), 1)
        self.assertIn("Net       -0.00017130443", payload["stdout"])
        self.assertNotIn("__OMP_TRANSCRIPT_FENCE_", payload["stdout"])
        self.assertEqual(transcript.callbacks, {})

    async def test_run_code_flushes_mesh_quality_and_mesh_check(self):
        class FakeTranscript:
            def __init__(self) -> None:
                self.callbacks: dict[str, object] = {}
                self._seq = 0

            def is_streaming(self) -> bool:
                return True

            def register_callback(self, callback, *args, **kwargs) -> str:
                del args, kwargs
                self._seq += 1
                cb_id = f"cb-{self._seq}"
                self.callbacks[cb_id] = callback
                return cb_id

            def unregister_callback(self, callback_id: str) -> None:
                self.callbacks.pop(callback_id, None)

            def emit(self, text: str) -> None:
                for cb in list(self.callbacks.values()):
                    cb(text)

        class FakeScheme:
            def __init__(self, transcript: FakeTranscript) -> None:
                self._transcript = transcript
                self.tail = ""

            def eval(self, expr: str) -> bool:
                marker = expr.split('"', 2)[1]
                self._transcript.emit(self.tail)
                self._transcript.emit(f"{marker}\n")
                return True

        transcript = FakeTranscript()
        scheme = FakeScheme(transcript)
        solver = _Solver(object())
        solver.transcript = transcript
        solver.scheme = scheme

        for cmd, head, tail in (
            (
                "session.settings.mesh.quality()",
                "Minimum Orthogonal Quality = 0.25\n",
                "Maximum Aspect Ratio = 18.5\n",
            ),
            (
                "session.settings.mesh.check()",
                "Checking mesh...\n",
                "Domain Extents: x = [-1, 1]\nDone.\n",
            ),
        ):
            scheme.tail = tail

            async def fake_run_code(self_backend, code: str, *, namespace=None, filename="<ansys-fluent-mcp>"):
                del self_backend, code, namespace, filename
                transcript.emit(head)
                return SimpleNamespace(status="ok", stdout=head, stderr="", error_code=None, warnings=[])

            backend = CompatPyFluentBackend()
            backend._solver = solver
            with patch.object(PyFluentBackend, "run_code", new=fake_run_code):
                result = await backend.run_code(cmd)
            self.assertIn(tail.strip(), result.stdout)
            self.assertEqual(result.stdout.count(head.strip()), 1)
            self.assertEqual(transcript.callbacks, {})

    async def test_run_code_skips_transcript_fence_when_write_to_file_true(self):
        class SpyTranscript:
            def __init__(self) -> None:
                self.registered = 0

            def is_streaming(self) -> bool:
                return True

            def register_callback(self, callback, *args, **kwargs) -> str:
                del callback, args, kwargs
                self.registered += 1
                return "cb-1"

            def unregister_callback(self, callback_id: str) -> None:
                del callback_id

        class SpyScheme:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def eval(self, expr: str) -> bool:
                self.calls.append(expr)
                return True

        async def fake_run_code(self_backend, code: str, *, namespace=None, filename="<ansys-fluent-mcp>"):
            del self_backend, code, namespace, filename
            return SimpleNamespace(status="ok", stdout="", stderr="", error_code=None, warnings=[])

        transcript = SpyTranscript()
        scheme = SpyScheme()
        solver = _Solver(object())
        solver.transcript = transcript
        solver.scheme = scheme
        backend = CompatPyFluentBackend()
        backend._solver = solver

        with patch.object(PyFluentBackend, "run_code", new=fake_run_code):
            await backend.run_code("session.settings.results.report.summary(write_to_file=True, file_name='x.txt')")
        self.assertEqual(transcript.registered, 0)
        self.assertEqual(scheme.calls, [])

        with patch.object(PyFluentBackend, "run_code", new=fake_run_code):
            await backend.run_code("session.settings.results.report.fluxes.mass_flow(zones=['inlet'], write_to_file=False)")
        self.assertEqual(transcript.registered, 1)
        self.assertEqual(len(scheme.calls), 1)


class ApiHelpPatchTests(unittest.TestCase):
    def test_api_help_patch_resolves_v242_settings_and_extracts_docstrings(self):
        from ansys.fluent.mcp.solve.catalog import help as mcp_help
        from pyfluent_mcp_compat.catalog import install_api_help_patch

        self.assertTrue(install_api_help_patch())
        self.assertTrue(getattr(mcp_help._resolve_settings_file, "_compat_patched", False))

        # Check the version preference without any machine-generated API tree.
        profile_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for version in ("v242", "v251"):
            settings = profile_root / version / "solver" / "settings.py"
            settings.parent.mkdir(parents=True)
            settings.write_text("# mock catalog path\n", encoding="utf-8")
        with patch.dict(
            os.environ,
            {
                "PYFLUENT_CODEGEN_OUTDIR": str(profile_root),
                "OMP_PYFLUENT_CATALOG_VERSION": "242",
            },
        ):
            resolved = mcp_help._resolve_settings_file()
            self.assertEqual(resolved.resolve(), (profile_root / "v242" / "solver" / "settings.py").resolve())

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PYFLUENT_CODEGEN_OUTDIR", None)
            pkg_resolved = mcp_help._resolve_settings_file()
            self.assertTrue(pkg_resolved.is_file())
            self.assertEqual(pkg_resolved.name, "settings.py")

        help_map = mcp_help.build_help_map(use_cache=False)
        self.assertGreater(len(help_map), 1000)
        for key in ("mass_flow", "quality", "restore_view"):
            self.assertIn(key, help_map)
            self.assertTrue(help_map[key].strip())


class ScreenshotViewTests(unittest.IsolatedAsyncioTestCase):
    def _make_solver(self, allowed_views: list[str] | None = None):
        restore_view = Mock()
        restore_view.view_name = SimpleNamespace(
            allowed_values=Mock(return_value=list(allowed_views or ["front", "isometric"]))
        )
        reset_to_default_view = Mock()
        views = SimpleNamespace(
            restore_view=restore_view,
            reset_to_default_view=reset_to_default_view,
        )
        solver = _Solver(object())
        solver.settings = SimpleNamespace(results=SimpleNamespace(graphics=SimpleNamespace(views=views)))
        return solver, restore_view, reset_to_default_view

    async def test_screenshot_applies_view_and_reports_view_applied(self):
        solver, restore_view, _ = self._make_solver()
        backend = CompatPyFluentBackend()
        backend._solver = solver
        with patch.object(
            PyFluentBackend,
            "screenshot",
            new=AsyncMock(return_value={"format": "png", "data": "iVBORw0KGgo=", "view": "front"}),
        ) as parent:
            out = await backend.screenshot(view="front")
        restore_view.assert_called_once_with(view_name="front")
        parent.assert_awaited_once_with(view="front")
        self.assertTrue(out["view_applied"])

    async def test_screenshot_rejects_unknown_view_before_capture(self):
        from ansys.fluent.mcp.common.errors import InvalidArgumentsError

        solver, restore_view, _ = self._make_solver(["front", "isometric"])
        backend = CompatPyFluentBackend()
        backend._solver = solver
        with patch.object(PyFluentBackend, "screenshot", new=AsyncMock()) as parent:
            with self.assertRaises(InvalidArgumentsError):
                await backend.screenshot(view="nonexistent")
        restore_view.assert_not_called()
        parent.assert_not_awaited()

    async def test_screenshot_without_view_does_not_restore_view(self):
        solver, restore_view, reset_view = self._make_solver()
        backend = CompatPyFluentBackend()
        backend._solver = solver
        with patch.object(
            PyFluentBackend,
            "screenshot",
            new=AsyncMock(return_value={"format": "png", "data": "iVBORw0KGgo=", "view": None}),
        ):
            out = await backend.screenshot(view=None)
        restore_view.assert_not_called()
        reset_view.assert_not_called()
        self.assertFalse(out["view_applied"])

    async def test_screenshot_rejects_empty_image_data(self):
        from ansys.fluent.mcp.common.errors import UpstreamError

        solver, _, _ = self._make_solver()
        backend = CompatPyFluentBackend()
        backend._solver = solver
        with patch.object(
            PyFluentBackend,
            "screenshot",
            new=AsyncMock(return_value={"format": "png", "data": "", "view": None}),
        ):
            with self.assertRaises(UpstreamError):
                await backend.screenshot(view=None)


if __name__ == "__main__":
    unittest.main()
