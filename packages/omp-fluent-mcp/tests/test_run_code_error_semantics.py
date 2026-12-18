import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from ansys.fluent.mcp.solve.backends.pyfluent import PyFluentBackend  # noqa: E402
from pyfluent_mcp_compat.backend import CompatPyFluentBackend  # noqa: E402


class RunCodeErrorSemanticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_fluent_error_line_in_ok_output_becomes_error_receipt(self):
        backend = CompatPyFluentBackend()

        async def fake_run_code(self_backend, code, *, namespace=None, filename="<ansys-fluent-mcp>"):
            del self_backend, code, namespace, filename
            return SimpleNamespace(
                status="ok",
                stdout="Error: File has wrong dimensions (2)\n",
                stderr="",
                return_value=None,
                warnings=[],
            )

        with patch.object(PyFluentBackend, "run_code", new=fake_run_code):
            result = await backend.run_code("solver.settings.file.read_case(file_name='case.cas.h5')")

        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_code, "fluent_tui_error")
        self.assertIn("File has wrong dimensions", result.message)
        self.assertIn("Error: File has wrong dimensions", result.stdout)

    async def test_normal_output_remains_ok(self):
        backend = CompatPyFluentBackend()

        async def fake_run_code(self_backend, code, *, namespace=None, filename="<ansys-fluent-mcp>"):
            del self_backend, code, namespace, filename
            return SimpleNamespace(
                status="ok",
                stdout="iteration 10: residuals converged\n",
                stderr="",
                return_value=None,
                warnings=[],
            )

        with patch.object(PyFluentBackend, "run_code", new=fake_run_code):
            result = await backend.run_code("print('ok')")

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.stdout, "iteration 10: residuals converged\n")


if __name__ == "__main__":
    unittest.main()
