import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ansys.fluent.mcp.common.models import ConnectResult

from pyfluent_mcp_compat.backend import CompatPyFluentBackend
from pyfluent_mcp_compat.tool_session import (
    case_snapshot_tool,
    journal_control_tool,
    resilient_control_tool,
)


class SessionToolWrapperTests(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_requires_the_right_argument(self):
        capture = await case_snapshot_tool(AsyncMock(), action="capture")
        apply = await case_snapshot_tool(AsyncMock(), action="apply")
        self.assertEqual(capture["error_code"], "invalid_arguments")
        self.assertEqual(apply["error_code"], "invalid_arguments")

    async def test_journal_and_resilient_forward(self):
        backend = AsyncMock()
        backend.journal_control.return_value = {"status": "ok"}
        backend.resilient_control.return_value = {"status": "ok"}
        await journal_control_tool(backend, action="status")
        backend.journal_control.assert_awaited_once_with(
            action="status", file_name=None, overwrite=False
        )
        await resilient_control_tool(backend, action="status")
        backend.resilient_control.assert_awaited_once_with(
            action="status", name=None, timeout=None, clear_events=False, resync=False
        )


class SnapshotBackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_capture_writes_new_file_and_hash(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory, "snapshot.cas.h5")

            class _Snapshot:
                fluent_version = "24.2"

                def save(self, path):
                    Path(path).write_bytes(b"case")
                    return Path(path)

                def close(self):
                    pass

            with patch(
                "ansys.fluent.core.CaseSnapshot.from_session",
                return_value=_Snapshot(),
            ):
                result = await backend.capture_snapshot(out_file=str(target))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["size"], 4)
        self.assertEqual(len(result["sha256"]), 64)

    async def test_capture_refuses_existing_output(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory, "snapshot.cas.h5")
            target.write_bytes(b"old")
            result = await backend.capture_snapshot(out_file=str(target))
        self.assertEqual(result["error_code"], "snapshot_output_exists")

    async def test_apply_maps_zone_mismatch(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory, "snapshot.cas.h5")
            target.write_bytes(b"case")

            class _Snapshot:
                def apply_to(self, solver, include_mesh=True):
                    raise ValueError("zones differ: outlet vs outlet-2")

                def close(self):
                    pass

            with patch(
                "ansys.fluent.core.CaseSnapshot.from_file",
                return_value=_Snapshot(),
            ):
                result = await backend.apply_snapshot(case_file=str(target))
        self.assertEqual(result["error_code"], "snapshot_zone_mismatch")


class JournalBackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_stop_and_existing_file_refusal(self):
        backend = CompatPyFluentBackend()
        calls = []

        class _Journal:
            def start(self, path):
                calls.append(("start", path))
                Path(path).write_text("# journal\n", encoding="utf-8")

            def stop(self):
                calls.append(("stop",))

        backend._solver = SimpleNamespace(journal=_Journal())
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory, "journal.py")
            start = await backend.journal_control(
                action="start", file_name=str(target)
            )
            self.assertEqual(start["status"], "ok")
            again = await backend.journal_control(
                action="start", file_name=str(target)
            )
            self.assertEqual(again["error_code"], "journal_already_active")
            stop = await backend.journal_control(action="stop")
            self.assertEqual(stop["status"], "ok")
            self.assertGreater(stop["size"], 0)
        self.assertEqual(calls[0][0], "start")
        self.assertEqual(calls[-1], ("stop",))


class ResilientBackendTests(unittest.IsolatedAsyncioTestCase):
    def _backend(self):
        backend = CompatPyFluentBackend()
        checkpoint = SimpleNamespace(to_dict=lambda: {"name": "cp1"})

        class _Resilient:
            config = SimpleNamespace(pool=SimpleNamespace(size=1))
            last_outcome = None
            journal = SimpleNamespace(to_script=lambda: [{"op": 1}])

            def checkpoint(self, name):
                return self._checkpoint

            def rollback(self, name=None):
                return self._checkpoint

            def undo(self):
                return {"op": "undo"}

            def redo(self):
                return {"op": "redo"}

            def wait_for_standbys(self, timeout=None):
                return True

            def disable(self):
                self.disabled = True

        resilient = _Resilient()
        resilient.checkpoints = [checkpoint]
        resilient._checkpoint = checkpoint
        backend._solver = SimpleNamespace(resilient=resilient)
        return backend

    async def test_status_and_checkpoint(self):
        backend = self._backend()
        with patch("ansys.fluent.core.resilient.is_resilient", return_value=True):
            status = await backend.resilient_control(action="status")
            checkpoint = await backend.resilient_control(
                action="checkpoint", name="cp1"
            )
        self.assertTrue(status["resilient"])
        self.assertEqual(status["pool_size"], 1)
        self.assertEqual(checkpoint["checkpoint"]["name"], "cp1")

    async def test_events_are_collected_and_cleared(self):
        backend = self._backend()
        backend._resilient_events.append({"kind": "checkpoint"})
        result = await backend.resilient_control(action="events", clear_events=True)
        self.assertEqual(result["returned"], 1)
        self.assertEqual(list(backend._resilient_events), [])

    async def test_wait_for_standbys_checkpoints_then_retries(self):
        backend = CompatPyFluentBackend()
        checkpoint = SimpleNamespace(to_dict=lambda: {"name": "auto-resync"})

        class _Resilient:
            def wait_for_standbys(self, timeout=None):
                return next(self.results)

            def checkpoint(self, name):
                self.checkpoint_name = name
                return checkpoint

        resilient = _Resilient()
        resilient.results = iter([False, True])
        backend._solver = SimpleNamespace(resilient=resilient)
        with patch("ansys.fluent.core.resilient.is_resilient", return_value=True):
            result = await backend.resilient_control(
                action="wait_for_standbys", timeout=5, resync=True
            )
        self.assertTrue(result["in_sync"])
        self.assertTrue(result["ready_for_failover"])
        self.assertEqual(result["resync"]["checkpoint"]["name"], "auto-resync")
        self.assertEqual(resilient.checkpoint_name, "auto-resync")

    async def test_wait_for_standbys_default_does_not_checkpoint(self):
        backend = CompatPyFluentBackend()

        class _Resilient:
            def __init__(self):
                self.checkpoint_calls = 0

            def wait_for_standbys(self, timeout=None):
                return False

            def checkpoint(self, name):
                self.checkpoint_calls += 1
                return SimpleNamespace(to_dict=lambda: {"name": name})

        resilient = _Resilient()
        backend._solver = SimpleNamespace(resilient=resilient)
        with patch("ansys.fluent.core.resilient.is_resilient", return_value=True):
            result = await backend.resilient_control(
                action="wait_for_standbys", timeout=5
            )
        self.assertFalse(result["in_sync"])
        self.assertIsNone(result["resync"])
        self.assertEqual(resilient.checkpoint_calls, 0)

    async def test_action_requires_resilient_mode(self):
        backend = self._backend()
        with patch("ansys.fluent.core.resilient.is_resilient", return_value=False):
            result = await backend.resilient_control(action="checkpoint", name="cp1")
        self.assertEqual(result["error_code"], "resilient_not_enabled")

    async def test_connect_fails_closed_when_enable_fails(self):
        backend = CompatPyFluentBackend()
        backend.disconnect = AsyncMock()
        with patch(
            "ansys.fluent.mcp.solve.backends.pyfluent.PyFluentBackend.connect",
            new=AsyncMock(return_value=ConnectResult(status="ok", backend_kind="pyfluent")),
        ), patch.object(
            backend, "_enable_resilient", side_effect=RuntimeError("standby failed")
        ):
            result = await backend.connect(resilient_mode=True)
        self.assertEqual(result.error_code, "resilient_enable_failed")
        backend.disconnect.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
