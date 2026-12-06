import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pyfluent_mcp_compat.adapter_file import inspect_saved_case_tool


class InspectSavedCaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_metadata_payload_and_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory, "case.cas.h5")
            case.write_bytes(b"case")
            payload = {
                "status": "ok",
                "case_file": str(case),
                "data_file": None,
                "data_loaded": False,
                "surfaces": {"inlet": {"surface_id": [3]}},
                "scalar_fields": ["temperature"],
                "vector_fields": ["velocity"],
            }
            with patch(
                "pyfluent_mcp_compat.adapter_file.run_child_module_file",
                return_value=(payload, None, "python.exe"),
            ):
                result = await inspect_saved_case_tool(None, case_file=str(case))
            self.assertEqual(result["status"], "ok")
            self.assertTrue(result["inputs_unchanged"])
            self.assertEqual(len(result["case_sha256"]), 64)
            self.assertEqual(result["interpreter"], "python.exe")

    async def test_missing_case_is_structured(self):
        result = await inspect_saved_case_tool(None, case_file="missing.cas.h5")
        self.assertEqual(result["error_code"], "input_missing")

    async def test_interpreter_error_is_returned(self):
        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory, "case.cas.h5")
            case.write_bytes(b"case")
            error = {"status": "error", "error_code": "interpreter_missing"}
            with patch(
                "pyfluent_mcp_compat.adapter_file.run_child_module_file",
                return_value=(None, error, None),
            ):
                result = await inspect_saved_case_tool(None, case_file=str(case))
            self.assertEqual(result["error_code"], "interpreter_missing")

    async def test_modified_input_blocks_success(self):
        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory, "case.cas.h5")
            case.write_bytes(b"case")

            def mutate(*args, **kwargs):
                case.write_bytes(b"changed")
                return ({"status": "ok", "surfaces": {}}, None, "python.exe")

            with patch(
                "pyfluent_mcp_compat.adapter_file.run_child_module_file",
                side_effect=mutate,
            ):
                result = await inspect_saved_case_tool(None, case_file=str(case))
            self.assertEqual(result["error_code"], "input_modified")

    async def test_child_error_payload_is_structured(self):
        with tempfile.TemporaryDirectory() as directory:
            case = Path(directory, "case.cas.h5")
            case.write_bytes(b"case")
            payload = {
                "error": {
                    "code": "file_session_failed",
                    "message": "cannot read case",
                }
            }
            with patch(
                "pyfluent_mcp_compat.adapter_file.run_child_module_file",
                return_value=(payload, None, "python.exe"),
            ):
                result = await inspect_saved_case_tool(None, case_file=str(case))
            self.assertEqual(result["error_code"], "file_session_failed")
            self.assertIn("cannot read case", result["message"])

    async def test_worker_case_only_does_not_call_field_data(self):
        from pyfluent_mcp_compat._workers import file_session_runner

        with patch.object(
            file_session_runner, "FileSession", side_effect=AssertionError("must not load")
        ):
            result = file_session_runner.handler(
                {"case_file": "case.cas.h5", "data_file": None}
            )
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data_loaded"])
        self.assertEqual(result["scalar_fields"], [])

    def test_field_alias_resolution_never_invents_fields(self):
        from pyfluent_mcp_compat._workers.file_session_runner import (
            resolve_requested_fields,
        )

        resolved, aliases, unknown = resolve_requested_fields(
            ["pressure", "velocity", "missing"],
            ["SV_P", "SV_K"],
            ["velocity"],
        )
        self.assertEqual(resolved, [("pressure", "SV_P"), ("velocity", "velocity")])
        self.assertEqual(aliases, {"pressure": "SV_P"})
        self.assertEqual(unknown, ["missing"])


if __name__ == "__main__":
    unittest.main()
