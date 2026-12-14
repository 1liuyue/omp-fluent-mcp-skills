import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pyfluent_mcp_compat.live_profile import verify_profile_live


class FakeBackend:
    instances = []

    def __init__(self):
        self.values = {"mesh.check_verbosity": 0}
        self.closed = False
        self.codes = []
        self.__class__.instances.append(self)

    async def connect(self, **kwargs):
        return SimpleNamespace(status="ok", endpoint="fake")

    async def validate_code(self, code):
        return SimpleNamespace(status="ok", error_code=None, message="ok")

    async def run_code(self, code):
        self.codes.append(code)
        if "read_case" in code:
            return SimpleNamespace(
                status="ok", error_code=None, return_value=None, stderr=""
            )
        if "scalar_fields.range('pressure')" in code:
            return SimpleNamespace(
                status="ok", error_code=None, return_value=[1.0, 2.0], stderr=""
            )
        return SimpleNamespace(
            status="error",
            error_code="unexpected_write",
            return_value=None,
            stderr="live profile probe must stay read-only",
        )

    async def get_state(self, *, paths, key=None):
        del key
        return {paths[0]: self.values[paths[0]]}

    async def disconnect(self):
        self.closed = True


class LiveProfileTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_probe_is_read_only_and_cross_session(self):
        FakeBackend.instances = []
        with tempfile.TemporaryDirectory() as td:
            mesh = Path(td) / "mesh.msh.h5"
            mesh.write_bytes(b"x")
            run_dir = Path(td) / "run"
            result = await verify_profile_live(
                mesh=mesh,
                run_dir=run_dir,
                product_version="24.2",
                iterations=2,
                backend_factory=FakeBackend,
            )
            self.assertFalse((run_dir / "checkpoints").exists())
            self.assertEqual(list(run_dir.glob("*.cas.h5")), [])
            self.assertEqual(list(run_dir.glob("*.dat.h5")), [])
        self.assertEqual(result["status"], "EVIDENCE-COMPLETE")
        self.assertTrue(result["read_only"])
        self.assertEqual(result["mode"], "read-only")
        self.assertEqual(result["iterations_executed"], 0)
        self.assertIn("not a gate PASS", result["verdict_scope"])
        self.assertEqual(result["first_session"]["pressure_range"], [1.0, 2.0])
        self.assertEqual(result["reload"]["pressure_range"], [1.0, 2.0])
        self.assertEqual(len(FakeBackend.instances), 2)
        self.assertTrue(all(item.closed for item in FakeBackend.instances))
        all_codes = [code for item in FakeBackend.instances for code in item.codes]
        for forbidden in (
            "hybrid_initialize",
            "iterate(",
            "write_case_data",
            "check_verbosity =",
        ):
            self.assertFalse(any(forbidden in code for code in all_codes), forbidden)

    async def test_divergent_probe_observations_are_not_evidence_complete(self):
        class DivergentBackend(FakeBackend):
            async def run_code(self, code):
                self.codes.append(code)
                if "read_case" in code:
                    return SimpleNamespace(
                        status="ok", error_code=None, return_value=None, stderr=""
                    )
                if "scalar_fields.range('pressure')" in code:
                    value = [1.0, 2.0] if len(self.__class__.instances) == 1 else [1.0, 3.0]
                    return SimpleNamespace(
                        status="ok", error_code=None, return_value=value, stderr=""
                    )
                return SimpleNamespace(
                    status="error",
                    error_code="unexpected_write",
                    return_value=None,
                    stderr="live profile probe must stay read-only",
                )

        DivergentBackend.instances = []
        with tempfile.TemporaryDirectory() as td:
            mesh = Path(td) / "mesh.msh.h5"
            mesh.write_bytes(b"x")
            result = await verify_profile_live(
                mesh=mesh,
                run_dir=Path(td) / "run",
                product_version="24.2",
                iterations=2,
                backend_factory=DivergentBackend,
            )
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["first_session"]["pressure_range"], [1.0, 2.0])
        self.assertEqual(result["second_session"]["pressure_range"], [1.0, 3.0])
