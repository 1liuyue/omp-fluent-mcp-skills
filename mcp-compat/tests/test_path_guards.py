import unittest
from types import SimpleNamespace

from pyfluent_mcp_compat.backend import CompatPyFluentBackend


class FluentPathGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_parametric_project_filename_percent_is_rejected(self):
        backend = CompatPyFluentBackend()
        result = await backend.run_code(
            'solver.settings.parametric_studies.initialize(project_filename="E:/run/a%20b")'
        )
        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_code, "invalid_fluent_path")

    async def test_parametric_case_basename_percent_is_rejected(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(
            scheme=SimpleNamespace(eval=lambda _: "stack(180w+80%).cas.h5")
        )
        result = await backend.run_code(
            'solver.settings.parametric_studies.initialize(project_filename="E:/run/param")'
        )
        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_code, "invalid_fluent_path")
        self.assertIn("case basename", result.message)

    async def test_parametric_tracked_case_path_percent_is_rejected(self):
        backend = CompatPyFluentBackend()
        backend._case_path = "stack(180w+80%).cas.h5"
        result = await backend.run_code(
            'solver.settings.parametric_studies.initialize(project_filename="E:/run/param")'
        )
        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_code, "invalid_fluent_path")

    def test_read_case_literal_is_tracked(self):
        backend = CompatPyFluentBackend()
        backend._remember_case_path(
            'solver.settings.file.read_case(file_name="E:/case/stack.cas.h5")'
        )
        self.assertEqual(backend._case_path, "E:/case/stack.cas.h5")

    async def test_run_code_tracks_read_case_path(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        from ansys.fluent.mcp.solve.backends.pyfluent import PyFluentBackend

        backend = CompatPyFluentBackend()
        result = SimpleNamespace(
            status="ok", stdout="", stderr="", error_code=None, warnings=[], message=None
        )
        with patch.object(PyFluentBackend, "run_code", new=AsyncMock(return_value=result)):
            await backend.run_code(
                'solver.settings.file.read_case(file_name="E:/case/stack(180w+80%).cas.h5")'
            )
        self.assertEqual(backend._case_path, "E:/case/stack(180w+80%).cas.h5")

    async def test_snapshot_output_percent_is_rejected_without_a_session(self):
        backend = CompatPyFluentBackend()
        result = await backend.capture_snapshot(out_file="E:/run/a%20b.cas.h5")
        self.assertEqual(result["error_code"], "invalid_fluent_path")

    async def test_journal_path_percent_is_rejected(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(journal=SimpleNamespace())
        result = await backend.journal_control(
            action="start", file_name="E:/run/a%20b.py"
        )
        self.assertEqual(result["error_code"], "invalid_fluent_path")


class ActualIterationTests(unittest.IsolatedAsyncioTestCase):
    def test_scheme_value_is_preferred(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(
            scheme=SimpleNamespace(eval=lambda _: 11),
            monitors=None,
        )
        self.assertEqual(backend._actual_iteration(), (11, "scheme"))

    def test_monitor_tail_is_fallback(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(
            scheme=SimpleNamespace(eval=lambda _: (_ for _ in ()).throw(RuntimeError("no scheme"))),
            monitors=SimpleNamespace(
                get_monitor_set_names=lambda: ["residual"],
                get_monitor_set_data=lambda _: (SimpleNamespace(__len__=lambda self: 3), {}),
            ),
        )
        # Use a list with a len() rather than a custom object.
        backend._solver.monitors.get_monitor_set_data = lambda _: ([1, 2, 3], {})
        self.assertEqual(backend._actual_iteration(), (3, "monitor"))

    async def test_solver_status_adds_actual_iteration(self):
        from unittest.mock import AsyncMock, patch

        from ansys.fluent.mcp.solve.backends.pyfluent import PyFluentBackend

        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(
            scheme=SimpleNamespace(eval=lambda _: 5),
            monitors=None,
        )
        payload = {"initialized": True, "iterations": 5, "solver_mode": "steady"}
        with patch.object(
            PyFluentBackend, "solver_status", new=AsyncMock(return_value=payload)
        ):
            result = await backend.solver_status()
        self.assertEqual(result["actual_iteration"], 5)
        self.assertEqual(result["requested_iterations"], 5)
        self.assertEqual(result["iteration_source"], "scheme")


if __name__ == "__main__":
    unittest.main()
