import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pyfluent_mcp_compat.adapter_file import inspect_saved_case_tool


class MetadataTests(unittest.IsolatedAsyncioTestCase):
    async def test_skip_worker_and_guard_mutation(self):
        with tempfile.TemporaryDirectory() as folder:
            case = Path(folder) / "unit.cas.h5"
            case.write_bytes(b"original")

            async def read(**opts):
                return await inspect_saved_case_tool(None, case_file=str(case), metadata_only=True, **opts)

            with patch("omp_platform.case_reader_fast.inspect_case_fast") as fast, patch(
                "pyfluent_mcp_compat.adapter_file.run_child_module_file"
            ) as worker:
                fast.return_value = {"status": "ok"}
                self.assertEqual((await read(fields=["pressure"]))["error_code"], "invalid_arguments")
                fast.assert_not_called()
                self.assertTrue((await read())["inputs_unchanged"])

                def change(*args):
                    case.write_bytes(b"modified")
                    return {"status": "ok"}

                fast.side_effect = change
                self.assertEqual((await read())["error_code"], "input_modified")
                worker.assert_not_called()
