import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np

from pyfluent_mcp_compat.backend import CompatPyFluentBackend
from pyfluent_mcp_compat.tool_fields import (
    compute_field_reduction_tool,
    get_field_data_tool,
)


class _FakeFieldData:
    def __init__(self):
        self.requests = []

    def surfaces(self):
        return {
            "inlet": {"surface_id": [3]},
            "outlet": {"surface_id": [4]},
        }

    def scalar_fields(self):
        return ["temperature"]

    def vector_fields(self):
        return ["velocity"]

    def get_field_data(self, request):
        self.requests.append(request)
        if getattr(request, "field_name", "") == "velocity":
            return {3: np.array([[1.0, 2.0, 3.0], [4.0, np.nan, 6.0]])}
        return {3: np.array([1.0, 2.0, np.nan])}


class FieldToolWrapperTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_field_data_forwards_and_writes_receipt(self):
        backend = AsyncMock()
        backend.get_field_data.return_value = {"status": "ok", "results": {}}
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory)
            (run_dir / ".evidence").mkdir()
            (run_dir / ".evidence" / "run.json").write_text("{}", encoding="utf-8")
            result = await get_field_data_tool(
                backend,
                field_name="temperature",
                surfaces=["inlet"],
                receipt_run_dir=directory,
            )
            self.assertTrue(result["receipt"].startswith(".evidence/v1/receipts/"))
            self.assertFalse((run_dir / "receipts").exists())
            receipt = json.loads((run_dir / result["receipt"]).read_text(encoding="utf-8"))
            self.assertEqual(receipt["tool"], "get_field_data")
            self.assertEqual(receipt["receipt_id"], result["receipt_id"])
            self.assertFalse(receipt["ephemeral"])

    async def test_reduction_forwards_all_arguments(self):
        backend = AsyncMock()
        backend.compute_field_reduction.return_value = {"status": "ok", "value": 1.0}
        result = await compute_field_reduction_tool(
            backend,
            operation="area_average",
            expression="StaticTemperature",
            locations=["outlet"],
            units="K",
        )
        self.assertEqual(result["value"], 1.0)
        backend.compute_field_reduction.assert_awaited_once_with(
            operation="area_average",
            expression="StaticTemperature",
            condition=None,
            locations=["outlet"],
            weight=None,
            units="K",
        )


class FieldBackendTests(unittest.IsolatedAsyncioTestCase):
    def _backend(self):
        backend = CompatPyFluentBackend()
        field_data = _FakeFieldData()
        backend._solver = SimpleNamespace(
            fields=SimpleNamespace(field_data=field_data)
        )
        return backend, field_data

    async def test_scalar_field_returns_bounded_stats(self):
        backend, _ = self._backend()
        result = await backend.get_field_data(
            field_name="temperature", surfaces=["inlet"], sample_limit=2
        )
        self.assertEqual(result["status"], "ok")
        entry = result["results"]["inlet"]
        self.assertEqual(entry["shape"], [3])
        self.assertEqual(entry["stats"]["finite_count"], 2)
        self.assertEqual(entry["finite_count"], 2)
        self.assertEqual(entry["nan_count"], 1)
        self.assertEqual(entry["sample"], [1.0, 2.0])

    async def test_vector_field_returns_component_stats(self):
        backend, _ = self._backend()
        result = await backend.get_field_data(
            field_name="velocity", surfaces=["inlet"], kind="vector", sample_limit=1
        )
        entry = result["results"]["inlet"]
        self.assertEqual(entry["shape"], [2, 3])
        self.assertEqual(entry["stats"]["component_1"]["nan_count"], 1)
        self.assertEqual(entry["non_finite_count"], 1)

    async def test_unknown_surface_and_field_are_structured(self):
        backend, _ = self._backend()
        surface = await backend.get_field_data(
            field_name="temperature", surfaces=["missing"]
        )
        self.assertEqual(surface["error_code"], "unknown_surface")
        self.assertIn("inlet", surface["available_surfaces"])
        field = await backend.get_field_data(
            field_name="missing", surfaces=["inlet"]
        )
        self.assertEqual(field["error_code"], "unknown_field")

    async def test_truncated_unknown_field_reports_complete_false(self):
        backend, field_data = self._backend()
        field_data.scalar_fields = lambda: [f"field-{index}" for index in range(60)]
        result = await backend.get_field_data(
            field_name="missing", surfaces=["inlet"]
        )
        self.assertEqual(result["error_code"], "unknown_field")
        self.assertFalse(result["complete"])
        self.assertEqual(len(result["available_fields"]), 50)

    async def test_sample_limit_must_be_between_one_and_256(self):
        backend, _ = self._backend()
        zero = await backend.get_field_data(
            field_name="temperature", surfaces=["inlet"], sample_limit=0
        )
        self.assertEqual(zero["error_code"], "invalid_arguments")
        high = await backend.get_field_data(
            field_name="temperature", surfaces=["inlet"], sample_limit=257
        )
        self.assertEqual(high["error_code"], "invalid_arguments")

    async def test_low_host_memory_rejects_before_solver_call(self):
        from unittest.mock import patch

        backend = CompatPyFluentBackend()
        with patch(
            "pyfluent_mcp_compat._resources.available_memory_bytes",
            return_value=100,
        ):
            result = await backend.get_field_data(
                field_name="temperature", surfaces=["inlet"]
            )
        self.assertEqual(result["error_code"], "insufficient_memory")
        self.assertIn("available_bytes", result)

    async def test_fluent_oom_is_classified_as_insufficient_memory(self):
        from unittest.mock import patch

        backend, field_data = self._backend()

        def boom(request):
            raise MemoryError("ST_Malloc: out of memory")

        field_data.get_field_data = boom
        with patch(
            "pyfluent_mcp_compat._resources.available_memory_bytes",
            return_value=8 * 1024**3,
        ):
            result = await backend.get_field_data(
                field_name="temperature", surfaces=["inlet"]
            )
        self.assertEqual(result["error_code"], "insufficient_memory")

    async def test_reduction_validates_required_arguments(self):
        backend, _ = self._backend()
        missing_weight = await backend.compute_field_reduction(
            operation="sum", expression="MassFlow", locations=["outlet"]
        )
        self.assertEqual(missing_weight["error_code"], "invalid_arguments")
        missing_expression = await backend.compute_field_reduction(
            operation="area_average", locations=["outlet"]
        )
        self.assertEqual(missing_expression["error_code"], "invalid_arguments")
        bad_weight = await backend.compute_field_reduction(
            operation="sum",
            expression="StaticPressure",
            locations=["outlet"],
            weight="AreaTypo",
        )
        self.assertEqual(bad_weight["error_code"], "invalid_arguments")

    async def test_reduction_calls_configured_method(self):
        backend, _ = self._backend()
        calls = []

        def area(locations):
            calls.append(locations)
            return 1.5

        backend._solver.fields.reduction = SimpleNamespace(area=area)
        result = await backend.compute_field_reduction(
            operation="area", locations=["outlet"], units="m^2"
        )
        self.assertEqual(result["value"], 1.5)
        self.assertEqual(result["units"], "m^2")
        self.assertEqual(calls, [["outlet"]])


if __name__ == "__main__":
    unittest.main()
