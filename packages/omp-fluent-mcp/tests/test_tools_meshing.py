import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pyfluent_mcp_compat.backend import CompatPyFluentBackend


class _Task:
    def __init__(self, name, state):
        self._name = name
        self._state = state

    def get_state(self):
        return self._state


class Workflow:
    def task_names(self):
        return ["Import Geometry", "Generate Volume Mesh"]

    def children(self):
        return [
            _Task("Import Geometry", {"state": "Up-to-date"}),
            _Task("Generate Volume Mesh", {"state": "Out-of-date"}),
        ]


class Meshing:
    def __init__(self):
        self.current_workflow = Workflow()

    def switch_to_solver(self):
        return SimpleNamespace(name="solver")


class MeshingStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_solver_session_reports_not_meshing(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace()
        result = await backend.meshing_status()
        self.assertFalse(result["meshing"])
        self.assertEqual(result["session_kind"], "SimpleNamespace")

    async def test_meshing_session_reports_tasks(self):
        backend = CompatPyFluentBackend()
        backend._solver = Meshing()
        result = await backend.meshing_status()
        self.assertTrue(result["meshing"])
        self.assertEqual(result["workflow_type"], "Workflow")
        self.assertEqual(result["task_names"][0], "Import Geometry")
        self.assertEqual(result["tasks"][1]["state"]["state"], "Out-of-date")

    async def test_switch_requires_meshing(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace()
        result = await backend.switch_to_solver()
        self.assertEqual(result["error_code"], "not_meshing_session")

    async def test_switch_adopts_returned_solver(self):
        backend = CompatPyFluentBackend()
        backend._solver = Meshing()
        new_solver = SimpleNamespace(name="solver")
        with patch(
            "pyfluent_mcp_compat.upstream.arm_solver_adoption",
            return_value=True,
        ):
            backend._solver.switch_to_solver = lambda: new_solver
            result = await backend.switch_to_solver()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["session_kind"], "solver_session")
        self.assertIs(backend._solver, new_solver)


if __name__ == "__main__":
    unittest.main()
