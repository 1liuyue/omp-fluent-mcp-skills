import math
import unittest
from types import SimpleNamespace

import numpy as np

from pyfluent_mcp_compat.backend import CompatPyFluentBackend
from pyfluent_mcp_compat.operations import _Operation


class _FakeMonitors:
    def __init__(self, data=None):
        self._data = data or {
            "residual": (
                np.array([1, 2, 3, 4]),
                {"continuity": np.array([1e-1, 1e-2, 1e-3, math.nan])},
            ),
            "mass-bal-rplot": (
                np.array([1, 2, 3]),
                {"mass-bal": np.array([0.1, 0.2, 0.3])},
            ),
        }

    def get_monitor_set_names(self):
        return list(self._data)

    def get_monitor_set_data(self, name):
        return self._data[name]

    def get_monitor_set_prop(self, name, prop):
        return {"title": name, "xlabel": "iter", "ylabel": "value"}.get(prop)


class MonitorBackendTests(unittest.IsolatedAsyncioTestCase):
    def _backend(self, monitors=None):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(monitors=monitors or _FakeMonitors())
        return backend

    async def test_tail_and_nan_are_reported_without_zero(self):
        backend = self._backend()
        result = await backend.get_monitors(tail=2)
        self.assertEqual(result["status"], "ok")
        residual = result["results"]["residual"]
        self.assertEqual(residual["points"], 4)
        self.assertEqual(residual["returned"], 2)
        self.assertEqual(residual["series"]["continuity"]["values"][-1], None)
        self.assertEqual(residual["non_finite_count"], 1)

    async def test_residual_filter_and_unknown_set(self):
        backend = self._backend()
        result = await backend.get_monitors(include_residuals=False)
        self.assertNotIn("residual", result["results"])
        unknown = await backend.get_monitors(monitor_sets=["missing"])
        self.assertEqual(unknown["error_code"], "unknown_monitor_set")
        self.assertIn("residual", unknown["available"])
        self.assertTrue(unknown["complete"])

    async def test_tail_uses_start_index_when_count_is_known(self):
        calls = []

        def get_data(name, start_index=0, end_index=None):
            calls.append((name, start_index))
            return np.array([start_index, start_index + 1]), {"continuity": np.array([1.0, 2.0])}

        manager = SimpleNamespace(
            _data_frames={"residual": {"df": SimpleNamespace(shape=(10, 2))}},
            get_monitor_set_names=lambda: ["residual"],
            get_monitor_set_data=get_data,
            get_monitor_set_prop=lambda name, prop: None,
        )
        backend = self._backend(manager)
        result = await backend.get_monitors(tail=2)
        self.assertEqual(calls, [("residual", 8)])
        self.assertEqual(result["results"]["residual"]["points"], 10)
        self.assertEqual(result["results"]["residual"]["returned"], 2)

    async def test_empty_monitors_are_unavailable(self):
        backend = self._backend(SimpleNamespace(
            get_monitor_set_names=lambda: [],
        ))
        result = await backend.get_monitors()
        self.assertEqual(result["error_code"], "monitors_unavailable")

    async def test_named_but_empty_monitors_are_unavailable(self):
        backend = self._backend(_FakeMonitors({
            "residual": (np.array([]), {"continuity": np.array([])}),
        }))
        result = await backend.get_monitors()
        self.assertEqual(result["error_code"], "monitors_unavailable")
        self.assertFalse(result["initialized"])

    async def test_interrupt_bypasses_busy_lifecycle(self):
        backend = CompatPyFluentBackend()
        calls = []

        def interrupt():
            calls.append("interrupt")

        backend._solver = SimpleNamespace(
            settings=SimpleNamespace(
                solution=SimpleNamespace(
                    run_calculation=SimpleNamespace(interrupt=interrupt)
                )
            ),
            scheme=SimpleNamespace(eval=lambda _: 10),
        )
        backend._lifecycle._operation = _Operation("run_code", "2026-01-01T00:00:00Z")
        self.assertIsNotNone(backend._lifecycle.busy_error())
        result = await backend.interrupt_solver(reason="test")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["interrupted"])
        self.assertEqual(result["iteration_before"], 10)
        self.assertEqual(result["iteration_after"], 10)
        self.assertEqual(calls, ["interrupt"])

    async def test_missing_interrupt_command_is_structured(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(
            settings=SimpleNamespace(solution=SimpleNamespace(run_calculation=SimpleNamespace())),
            scheme=None,
        )
        result = await backend.interrupt_solver()
        self.assertEqual(result["error_code"], "interrupt_unavailable")


if __name__ == "__main__":
    unittest.main()
