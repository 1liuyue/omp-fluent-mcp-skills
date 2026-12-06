import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ansys.fluent.core import ExposureLevel

from pyfluent_mcp_compat.backend import CompatPyFluentBackend
from pyfluent_mcp_compat.tool_settings import (
    set_exposure_level_tool,
    settings_outline_tool,
)


class SettingsToolWrapperTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_paths_are_invalid(self):
        result = await settings_outline_tool(AsyncMock(), paths=[])
        self.assertEqual(result["error_code"], "invalid_arguments")

    async def test_outline_forwards_options(self):
        backend = AsyncMock()
        backend.settings_outline.return_value = {"status": "ok", "results": {}}
        result = await settings_outline_tool(
            backend,
            paths=["setup/models/viscous"],
            include_state=True,
            include_print_state=True,
            max_items=10,
        )
        self.assertEqual(result["status"], "ok")
        backend.settings_outline.assert_awaited_once_with(
            paths=["setup/models/viscous"],
            include_state=True,
            include_print_state=True,
            max_items=10,
        )

    async def test_exposure_tool_forwards_level(self):
        backend = AsyncMock()
        backend.set_exposure_level.return_value = {"status": "ok", "current": "beta"}
        result = await set_exposure_level_tool(backend, level="beta")
        self.assertEqual(result["current"], "beta")
        backend.set_exposure_level.assert_awaited_once_with(level="beta")


class _FakeSettings:
    def __init__(self):
        self._global_exposure_level = ExposureLevel.STABLE
        self.applied = []

    def set_exposure_level(self, level):
        self.applied.append(level)
        self._global_exposure_level = level


class SettingsBackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_exposure_level_reports_previous_and_current(self):
        backend = CompatPyFluentBackend()
        settings = _FakeSettings()
        backend._solver = SimpleNamespace(settings=settings)
        result = await backend.set_exposure_level(level="beta")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["previous"], "stable")
        self.assertEqual(result["current"], "beta")
        self.assertTrue(result["session_only"])
        self.assertEqual(settings.applied, [ExposureLevel.BETA])

    async def test_set_exposure_level_rejects_unknown_level(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(settings=_FakeSettings())
        result = await backend.set_exposure_level(level="gamma")
        self.assertEqual(result["error_code"], "invalid_arguments")

    async def test_outline_isolates_one_bad_path(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace(settings=object())
        good = SimpleNamespace(
            child_names=["model"],
            get_active_child_names=lambda: ["model"],
            command_names=[],
            get_active_command_names=lambda: [],
            is_active=lambda: True,
            is_read_only=lambda: False,
            allowed_values=lambda: ["laminar", "k-omega"],
            exposure_level="stable",
        )

        def fake_resolve(root, path):
            if path == "bad/path":
                raise KeyError(path)
            return good

        with patch(
            "ansys.fluent.mcp.solve.backends.introspection.resolve_path",
            side_effect=fake_resolve,
        ):
            result = await backend.settings_outline(
                paths=["setup/models/viscous", "bad/path"]
            )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["resolved"], 1)
        self.assertTrue(result["results"]["setup/models/viscous"]["exists"])
        self.assertEqual(
            result["results"]["setup/models/viscous"]["active_child_names"], ["model"]
        )
        self.assertEqual(result["results"]["bad/path"]["error_code"], "path_probe_failed")


if __name__ == "__main__":
    unittest.main()
