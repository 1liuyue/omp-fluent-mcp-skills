import unittest
from types import SimpleNamespace

from pyfluent_mcp_compat.backend import CompatPyFluentBackend


class _DesignPoints:
    def get_object_names(self):
        return ["Base DP", "DP1"]

    def __getitem__(self, name):
        return SimpleNamespace(
            input_parameters=SimpleNamespace(
                get_state=lambda: {"inlet1_vel": 1.0, "inlet1_temp": 300.0}
            )
        )


class _Study:
    design_points = _DesignPoints()
    current_design_point = SimpleNamespace(get_state=lambda: "Base DP")


class _Studies:
    def get_object_names(self):
        return ["study1"]

    def __getitem__(self, name):
        return _Study()


class ParametricStudyTests(unittest.IsolatedAsyncioTestCase):
    def _backend(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(
            settings=SimpleNamespace(
                parametric_studies=_Studies(),
                current_parametric_study=SimpleNamespace(get_state=lambda: "study1"),
            )
        )
        return backend

    async def test_lists_studies_and_design_points(self):
        result = await self._backend().describe_parametric_study()
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["initialized"])
        self.assertEqual(result["current_parametric_study"], "study1")
        self.assertEqual(result["studies"]["study1"]["design_points"], ["Base DP", "DP1"])
        self.assertEqual(
            result["studies"]["study1"]["current_design_point"], "Base DP"
        )

    async def test_no_study_returns_initialized_false(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(
            settings=SimpleNamespace(
                parametric_studies=SimpleNamespace(get_object_names=lambda: []),
                current_parametric_study=SimpleNamespace(
                    get_state=lambda: (_ for _ in ()).throw(RuntimeError("inactive"))
                ),
            )
        )
        result = await backend.describe_parametric_study()
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["initialized"])
        self.assertEqual(result["studies"], {})
        self.assertIn("inactive", result["current_error"])

    async def test_include_inputs_is_bounded(self):
        result = await self._backend().describe_parametric_study(include_inputs=True)
        inputs = result["studies"]["study1"]["input_parameters"]
        self.assertEqual(inputs["Base DP"]["inlet1_vel"], 1.0)

    async def test_unknown_study_is_structured(self):
        result = await self._backend().describe_parametric_study(study="missing")
        self.assertEqual(result["error_code"], "parametric_study_unavailable")
        self.assertIn("study1", result["available"])
        self.assertTrue(result["complete"])

    async def test_missing_settings_path_is_structured(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(settings=SimpleNamespace())
        result = await backend.describe_parametric_study()
        self.assertEqual(result["error_code"], "parametric_study_unavailable")


if __name__ == "__main__":
    unittest.main()
