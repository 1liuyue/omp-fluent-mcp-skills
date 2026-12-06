import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyfluent_mcp_compat.tools import compare_files_sequential


class _FakeBackend:
    active = 0
    max_active = 0
    commands = []
    disconnect_error: Exception | None = None
    disconnect_delay: float = 0.0

    def __init__(self, *, label):
        self.label = label

    def is_connected(self):
        return False

    async def connect(self, **kwargs):
        self.__class__.active += 1
        self.__class__.max_active = max(self.__class__.max_active, self.__class__.active)
        self.launch = kwargs
        return SimpleNamespace(status="ok")

    async def run_code(self, code):
        self.__class__.commands.append(code)
        return SimpleNamespace(status="ok", error_code=None)

    async def disconnect(self):
        if self.disconnect_delay:
            await asyncio.sleep(self.disconnect_delay)
        self.__class__.active -= 1
        if self.disconnect_error is not None:
            raise self.disconnect_error


class _NoCheckBackend:
    """A backend without an ``is_connected`` post-check."""

    def __init__(self, *, label):
        self.label = label

    async def connect(self, **kwargs):
        self.launch = kwargs
        return SimpleNamespace(status="ok")

    async def run_code(self, code):
        _FakeBackend.commands.append(code)
        return SimpleNamespace(status="ok", error_code=None)

    async def disconnect(self):
        return None


def _cases(directory):
    first = Path(directory) / "a.cas.h5"
    second = Path(directory) / "b.cas.h5"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    return first, second


async def _compare(first, second, backend_factory, **kwargs):
    snapshots = iter(({"global_state": {"id": "a"}}, {"global_state": {"id": "b"}}))
    with patch(
        "pyfluent_mcp_compat.tools.collect_compare_snapshot",
        new=AsyncMock(side_effect=lambda backend: next(snapshots)),
    ):
        return await compare_files_sequential(
            path_a=str(first),
            path_b=str(second),
            product_version="24.2",
            backend_factory=backend_factory,
            **kwargs,
        )


class CompareExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _FakeBackend.active = 0
        _FakeBackend.max_active = 0
        _FakeBackend.commands = []
        _FakeBackend.disconnect_error = None
        _FakeBackend.disconnect_delay = 0.0

    async def test_two_snapshots_never_keep_two_sessions_resident(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = _cases(directory)
            result = await _compare(first, second, _FakeBackend)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(_FakeBackend.max_active, 1)
        self.assertEqual(len(_FakeBackend.commands), 2)
        self.assertTrue(all("lightweight_setup" not in code for code in _FakeBackend.commands))
        self.assertEqual(result["launch"]["ui_mode"], "no_gui")

    async def test_each_owned_session_reports_its_own_cleanup_proof(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = _cases(directory)
            result = await _compare(first, second, _FakeBackend)

        self.assertEqual(result["status"], "ok")
        self.assertEqual([s["role"] for s in result["sessions"]], ["a", "b"])
        for session in result["sessions"]:
            self.assertTrue(session["cleanup"]["attempted"])
            self.assertTrue(session["cleanup"]["ok"])
            self.assertEqual(session["cleanup"]["verified_by"], "is_connected=False")
            self.assertEqual(session["snapshot_summary"]["named_families"], 0)

    async def test_cleanup_failure_after_successful_reads_is_a_structured_error(self):
        _FakeBackend.disconnect_error = RuntimeError("session still resident")
        with tempfile.TemporaryDirectory() as directory:
            first, second = _cases(directory)
            result = await _compare(first, second, _FakeBackend)

        self.assertNotEqual(result["status"], "ok")
        self.assertEqual(result["error_code"], "compare-cleanup-unconfirmed")
        self.assertIn("next_step", result)
        self.assertEqual(result["sessions"][0]["cleanup"]["status"], "error")
        self.assertFalse(result["sessions"][0]["cleanup"]["ok"])
        self.assertEqual(len(result["snapshots"]), 2)
        self.assertIn("diff_count", result["partial_result"])

    async def test_cleanup_timeout_is_reported_and_never_swallowed(self):
        _FakeBackend.disconnect_delay = 1.0
        with tempfile.TemporaryDirectory() as directory:
            first, second = _cases(directory)
            result = await _compare(
                first, second, _FakeBackend, disconnect_timeout_s=0.01
            )

        self.assertNotEqual(result["status"], "ok")
        self.assertEqual(result["error_code"], "compare-cleanup-unconfirmed")
        self.assertEqual(result["sessions"][0]["cleanup"]["status"], "timeout")
        self.assertIn("did not finish", result["sessions"][0]["cleanup"]["error"])

    async def test_read_failure_keeps_the_session_cleanup_proof(self):
        class _BadRead(_FakeBackend):
            async def run_code(self, code):
                self.__class__.commands.append(code)
                return SimpleNamespace(status="error", error_code="read-error", message="bad case")

        with tempfile.TemporaryDirectory() as directory:
            first, second = _cases(directory)
            result = await _compare(first, second, _BadRead)

        self.assertEqual(result["error_code"], "compare-read-failed")
        self.assertTrue(result["sessions"][0]["cleanup"]["ok"])
        self.assertEqual(result["sessions"][1]["cleanup"]["status"], "not-started")

    async def test_disconnect_without_a_connection_check_still_reports_its_basis(self):
        _FakeBackend.commands = []
        with tempfile.TemporaryDirectory() as directory:
            first, second = _cases(directory)
            result = await _compare(first, second, _NoCheckBackend)

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "compare-cleanup-unconfirmed")
        self.assertEqual(
            result["sessions"][0]["cleanup"]["status"], "unverified"
        )
        self.assertIsNotNone(result["sessions"][0]["snapshot_summary"])


if __name__ == "__main__":
    unittest.main()
