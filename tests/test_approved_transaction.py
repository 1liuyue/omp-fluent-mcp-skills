"""Approved Transaction tests: guard order, rollback, idempotency and receipts."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform.approved_transaction import (  # noqa: E402
    ApprovedTransaction,
    CheckpointRef,
    ResilientCheckpointAdapter,
    RollbackProof,
    TransactionBlocked,
    TransactionConflict,
    TransactionContention,
    TransactionFailed,
    transaction_receipt_id,
)
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.guarded_run import GuardedFluentRun  # noqa: E402
from omp_platform.permission_grant import revoke_grant  # noqa: E402


class _Node:
    def __init__(self, value):
        self.value = value
        self.set_calls = 0

    def get_state(self):
        return self.value

    def set_state(self, value):
        self.set_calls += 1
        self.value = value


class _MismatchNode(_Node):
    """A node whose write lands but whose readback stays stale."""

    def __init__(self, value):
        super().__init__(value)
        self.reported = value

    def get_state(self):
        return self.reported

    def set_state(self, value):
        self.set_calls += 1
        self.value = value


class _ErrorNode(_Node):
    def __init__(self, value, error: BaseException):
        super().__init__(value)
        self.error = error

    def set_state(self, value):
        self.set_calls += 1
        raise self.error


class _RecordingAdapter:
    """Deterministic checkpoint adapter with an optional state restore hook."""

    mode = "test-resilient"

    def __init__(self):
        self.armed: list[CheckpointRef] = []
        self.rollbacks: list[CheckpointRef] = []
        self.restore = None
        self.fail_arm = False
        self.fail_rollback = False
        self._seq = 0

    def arm(self, *, transaction_id: str) -> CheckpointRef:
        if self.fail_arm:
            raise RuntimeError("checkpoint store unavailable")
        self._seq += 1
        checkpoint = CheckpointRef(
            mode=self.mode,
            name=f"cp-{self._seq}",
            identity=f"checkpoints/cp-{self._seq}.cas.h5",
            journal_seq=self._seq,
            include_data=True,
            created_utc="2026-01-01T00:00:00Z",
        )
        self.armed.append(checkpoint)
        return checkpoint

    def rollback(self, checkpoint: CheckpointRef) -> RollbackProof:
        self.rollbacks.append(checkpoint)
        if self.fail_rollback:
            raise RuntimeError("checkpoint restore failed")
        if self.restore is not None:
            self.restore()
        return RollbackProof(
            attempted=True,
            restored=True,
            identity=checkpoint.identity,
            mode=checkpoint.mode,
            restored_utc="2026-01-01T00:00:01Z",
        )


class _NoProofAdapter(_RecordingAdapter):
    """An adapter that signals a successful restore by simply not raising."""

    def rollback(self, checkpoint: CheckpointRef):
        self.rollbacks.append(checkpoint)
        return None


class _RevokeDuringCheckpoint(_RecordingAdapter):
    def __init__(self, run_dir: Path):
        super().__init__()
        self.run_dir = run_dir

    def arm(self, *, transaction_id: str) -> CheckpointRef:
        checkpoint = super().arm(transaction_id=transaction_id)
        revoke_grant(self.run_dir)
        return checkpoint


class _RevokeDuringWrite(_Node):
    def __init__(self, value, run_dir: Path):
        super().__init__(value)
        self.run_dir = run_dir

    def set_state(self, value):
        super().set_state(value)
        revoke_grant(self.run_dir)


class _ReturnedCheckpoint:
    def __init__(self, name: str, path: str):
        self.name = name
        self.path = path
        self.include_data = True
        self.journal_seq = 1
        self.created_at = 0.0


class _FakeResilientSession:
    def __init__(self, restored: _ReturnedCheckpoint):
        self._restored = restored

    def checkpoint(self, name: str) -> _ReturnedCheckpoint:
        return _ReturnedCheckpoint(name, "checkpoints/cp-1.cas.h5")

    def rollback(self, name: str | None = None) -> _ReturnedCheckpoint:
        return self._restored


class _RunHarness(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.source = self.tmp_path / "source.cas.h5"
        self.source.write_bytes(b"mock-case-content")
        self.run_dir = self.tmp_path / "run_transaction_01"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def init_run(self, *, scope: str = "write-approved") -> RunArtifactStore:
        with GuardedFluentRun(
            self.run_dir,
            mode="resume",
            decision="Approved Transaction unit test",
            inputs={"case": self.source},
            strict_validate=False,
            grantor="unit-test-human",
            grant_scope=scope,
        ):
            pass
        return RunArtifactStore(self.run_dir)

    def transaction(self, adapter=None, **kwargs) -> ApprovedTransaction:
        return ApprovedTransaction(
            self.run_dir,
            step_id=kwargs.pop("step_id", "validate_setup"),
            capability=kwargs.pop("capability", "fluent-write"),
            checkpoint_adapter=adapter,
            **kwargs,
        )

    def run_doc(self) -> dict:
        return json.loads(
            RunArtifactStore(self.run_dir).path_for("run.json").read_text(encoding="utf-8")
        )

    def receipt(self, key: str) -> dict:
        path = RunArtifactStore(self.run_dir).path_for(
            f"raw/{transaction_receipt_id(key)}.json"
        )
        return json.loads(path.read_text(encoding="utf-8"))

    def receipts(self) -> list[dict]:
        directory = RunArtifactStore(self.run_dir).layout.version_dir() / "receipts"
        if not directory.is_dir():
            return []
        return [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(directory.glob("*.json"))
        ]


class TestApprovedTransactionGuards(_RunHarness):
    def test_removed_grant_blocks_before_set_state(self) -> None:
        self.init_run()
        revoke_grant(self.run_dir)
        node = _Node("old")
        adapter = _RecordingAdapter()
        transaction = self.transaction(adapter)
        with self.assertRaises(TransactionBlocked) as ctx:
            transaction.execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="no-grant",
            )
        self.assertEqual(node.set_calls, 0)
        self.assertEqual(adapter.armed, [])
        self.assertIn("permission grant", str(ctx.exception).lower())
        blocked = [item for item in self.receipts() if item["outcome"] == "blocked"]
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0]["verdict"], "BLOCKED")
        self.assertIsNone(blocked[0]["grant_id"])
        self.assertIn("revoked", blocked[0]["error"])

    def test_missing_checkpoint_capability_blocks_before_set_state(self) -> None:
        self.init_run()
        node = _Node("old")
        transaction = self.transaction(None)
        with self.assertRaises(TransactionBlocked) as ctx:
            transaction.execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="no-checkpoint",
            )
        self.assertEqual(node.set_calls, 0)
        self.assertIn("checkpoint", str(ctx.exception).lower())
        blocked = [item for item in self.receipts() if item["outcome"] == "blocked"]
        self.assertEqual(len(blocked), 1)
        self.assertIsNone(blocked[0]["checkpoint"])
        self.assertEqual(blocked[0]["verdict"], "BLOCKED")

    def test_checkpoint_arm_failure_blocks_before_set_state(self) -> None:
        self.init_run()
        node = _Node("old")
        adapter = _RecordingAdapter()
        adapter.fail_arm = True
        with self.assertRaises(TransactionBlocked) as ctx:
            self.transaction(adapter).execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="arm-failure",
            )
        self.assertEqual(node.set_calls, 0)
        self.assertIn("could not be armed", str(ctx.exception))
        blocked = [item for item in self.receipts() if item["outcome"] == "blocked"]
        self.assertEqual(len(blocked), 1)
        self.assertIn("could not be armed", blocked[0]["error"])

    def test_grant_revoked_after_checkpoint_blocks_before_set_state(self) -> None:
        self.init_run()
        node = _Node("old")
        adapter = _RevokeDuringCheckpoint(self.run_dir)
        with self.assertRaises(TransactionBlocked) as ctx:
            self.transaction(adapter).execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="revoked-after-checkpoint",
            )
        self.assertEqual(node.set_calls, 0)
        self.assertEqual(len(adapter.armed), 1)
        self.assertIn("no longer authorizes", str(ctx.exception))
        blocked = [item for item in self.receipts() if item["outcome"] == "blocked"]
        self.assertEqual(len(blocked), 1)
        self.assertIsNotNone(blocked[0]["checkpoint"])

    def test_step_that_disallows_capability_blocks_before_set_state(self) -> None:
        self.init_run()
        node = _Node("old")
        adapter = _RecordingAdapter()
        transaction = self.transaction(
            adapter, step_id="audit_convergence_conservation", capability="fluent-write"
        )
        with self.assertRaises(TransactionBlocked) as ctx:
            transaction.execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="wrong-step",
            )
        self.assertEqual(node.set_calls, 0)
        self.assertIn("does not allow capability", str(ctx.exception))


class TestApprovedTransactionOutcomes(_RunHarness):
    def test_success_persists_evidence_complete_receipt(self) -> None:
        self.init_run()
        node = _Node("old")
        adapter = _RecordingAdapter()
        result = self.transaction(adapter).execute(
            node,
            "new",
            target="solution.methods.test",
            reason="unit test",
            idempotency_key="success-1",
        )
        self.assertEqual(node.value, "new")
        self.assertEqual(result.verdict, "EVIDENCE-COMPLETE")
        self.assertFalse(result.duplicate)
        self.assertEqual(result.after, "new")

        run_doc = self.run_doc()
        grant = run_doc["authorization"]["grant"]
        receipt = self.receipt("success-1")
        self.assertEqual(receipt["schema"], "approved-transaction-receipt/1")
        self.assertEqual(receipt["kind"], "approved_transaction")
        self.assertEqual(receipt["tool"], "approved_transaction")
        self.assertEqual(receipt["run"]["run_id"], run_doc["run_id"])
        self.assertEqual(receipt["contract_revision"], run_doc["contract_revision"])
        self.assertEqual(receipt["step"], "validate_setup")
        self.assertEqual(receipt["capability"], "fluent-write")
        self.assertEqual(receipt["grant_id"], grant["grant_id"])
        self.assertEqual(receipt["grant_scope"], "write-approved")
        self.assertTrue(receipt["transaction_id"])
        self.assertEqual(receipt["idempotency_key"], "success-1")
        self.assertEqual(receipt["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(receipt["verdict_cap"], "EVIDENCE-COMPLETE")
        self.assertEqual(receipt["before"], "old")
        self.assertEqual(receipt["after"], "new")
        self.assertEqual(receipt["readback"], {"observed": "new", "matches": True})
        self.assertEqual(receipt["checkpoint"]["mode"], adapter.mode)
        self.assertEqual(receipt["checkpoint"]["identity"], adapter.armed[0].identity)
        self.assertTrue(receipt["checkpoint"]["armed_utc"])
        self.assertFalse(receipt["rollback"]["attempted"])
        self.assertEqual(receipt["receipt_id"], transaction_receipt_id("success-1"))

        manifest = json.loads(
            RunArtifactStore(self.run_dir)
            .path_for("manifest.json")
            .read_text(encoding="utf-8")
        )
        self.assertIn(transaction_receipt_id("success-1"), manifest["artifacts"])
        self.assertEqual(result.receipt["verdict"], "EVIDENCE-COMPLETE")
        self.assertTrue((self.run_dir / str(result.receipt_path)).is_file())

    def test_readback_mismatch_rolls_back_and_persists_failed_receipt(self) -> None:
        self.init_run()
        node = _MismatchNode("old")
        adapter = _RecordingAdapter()
        with self.assertRaises(TransactionFailed) as ctx:
            self.transaction(adapter).execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="mismatch-1",
            )
        error = ctx.exception
        self.assertEqual(error.failure_kind, "readback-mismatch")
        self.assertEqual(node.set_calls, 1)
        self.assertEqual(len(adapter.rollbacks), 1)
        self.assertEqual(adapter.rollbacks[0].identity, adapter.armed[0].identity)
        self.assertIn("readback mismatch", str(error))

        receipt = self.receipt("mismatch-1")
        self.assertEqual(receipt["verdict"], "FAIL")
        self.assertEqual(receipt["outcome"], "failed")
        self.assertEqual(receipt["readback"], {"observed": "old", "matches": False})
        self.assertTrue(receipt["rollback"]["attempted"])
        self.assertTrue(receipt["rollback"]["restored"])
        self.assertTrue(receipt["rollback"]["before_restored"])
        self.assertIn("readback mismatch", receipt["error"])

    def test_setter_error_rolls_back_and_persists_failed_receipt(self) -> None:
        self.init_run()
        node = _ErrorNode("old", RuntimeError("inactive path"))
        adapter = _RecordingAdapter()
        with self.assertRaises(TransactionFailed) as ctx:
            self.transaction(adapter).execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="write-error",
            )
        self.assertIs(ctx.exception.original_error, node.error)
        self.assertEqual(node.set_calls, 1)
        self.assertEqual(len(adapter.rollbacks), 1)
        receipt = self.receipt("write-error")
        self.assertEqual(receipt["verdict"], "FAIL")
        self.assertEqual(receipt["outcome"], "failed")
        self.assertIn("inactive path", receipt["error"])
        self.assertTrue(receipt["rollback"]["restored"])

    def test_rollback_without_explicit_proof_counts_as_restored(self) -> None:
        self.init_run()
        node = _MismatchNode("old")
        adapter = _NoProofAdapter()
        with self.assertRaises(TransactionFailed):
            self.transaction(adapter).execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="rollback-no-proof",
            )
        self.assertEqual(len(adapter.rollbacks), 1)
        receipt = self.receipt("rollback-no-proof")
        self.assertEqual(receipt["verdict"], "FAIL")
        self.assertTrue(receipt["rollback"]["restored"])

    def test_rollback_failure_is_recorded_and_escalated(self) -> None:
        self.init_run()
        node = _MismatchNode("old")
        adapter = _RecordingAdapter()
        adapter.fail_rollback = True
        with self.assertRaises(TransactionFailed) as ctx:
            self.transaction(adapter).execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="rollback-failure",
            )
        self.assertEqual(ctx.exception.failure_kind, "readback-mismatch")
        self.assertFalse(ctx.exception.rollback["restored"])
        self.assertEqual(ctx.exception.recovery_route, "escalate-human")
        self.assertIn("rollback not proven", str(ctx.exception))
        receipt = self.receipt("rollback-failure")
        self.assertFalse(receipt["rollback"]["restored"])
        self.assertIn("checkpoint restore failed", receipt["rollback"]["error"])

    def test_grant_revoked_before_commit_rolls_back_and_fails(self) -> None:
        self.init_run()
        node = _RevokeDuringWrite("old", self.run_dir)
        adapter = _RecordingAdapter()
        with self.assertRaises(TransactionFailed) as ctx:
            self.transaction(adapter).execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="revoked-before-commit",
            )
        self.assertEqual(ctx.exception.failure_kind, "grant-revoked-before-commit")
        self.assertEqual(node.set_calls, 1)
        self.assertEqual(len(adapter.rollbacks), 1)
        receipt = self.receipt("revoked-before-commit")
        self.assertEqual(receipt["verdict"], "FAIL")
        self.assertIn("revoked before commit", receipt["error"])


class TestApprovedTransactionIdempotency(_RunHarness):
    def test_duplicate_key_does_not_reapply_the_write(self) -> None:
        self.init_run()
        node = _Node("old")
        adapter = _RecordingAdapter()
        transaction = self.transaction(adapter)
        first = transaction.execute(
            node,
            "new",
            target="solution.methods.test",
            reason="unit test",
            idempotency_key="duplicate-1",
        )
        second = transaction.execute(
            node,
            "new",
            target="solution.methods.test",
            reason="unit test",
            idempotency_key="duplicate-1",
        )
        self.assertEqual(node.set_calls, 1)
        self.assertEqual(len(adapter.armed), 1)
        self.assertTrue(second.duplicate)
        self.assertEqual(second.after, "new")
        self.assertEqual(second.transaction_id, first.transaction_id)
        matching = [
            item
            for item in self.receipts()
            if item.get("idempotency_key") == "duplicate-1"
        ]
        self.assertEqual(len(matching), 1)
        self.assertEqual(second.receipt["receipt_id"], transaction_receipt_id("duplicate-1"))

    def test_idempotency_key_reuse_for_different_scope_conflicts(self) -> None:
        self.init_run()
        node = _Node("old")
        adapter = _RecordingAdapter()
        transaction = self.transaction(adapter)
        transaction.execute(
            node,
            "new",
            target="solution.methods.first",
            reason="unit test",
            idempotency_key="reuse-scope",
        )
        with self.assertRaises(TransactionConflict) as ctx:
            transaction.execute(
                _Node("other"),
                "other",
                target="solution.methods.second",
                reason="unit test",
                idempotency_key="reuse-scope",
            )
        self.assertEqual(
            ctx.exception.conflicts["target"],
            {"recorded": "solution.methods.first", "requested": "solution.methods.second"},
        )
        self.assertEqual(node.set_calls, 1)
        self.assertEqual(len(adapter.armed), 1)

        other_adapter = _RecordingAdapter()
        with self.assertRaises(TransactionConflict) as ctx_step:
            self.transaction(
                other_adapter, step_id="audit_inputs", capability="mesh-write"
            ).execute(
                _Node("other"),
                "other",
                target="solution.methods.first",
                reason="unit test",
                idempotency_key="reuse-scope",
            )
        self.assertIn("step", ctx_step.exception.conflicts)
        self.assertIn("capability", ctx_step.exception.conflicts)
        self.assertEqual(other_adapter.armed, [])

    def test_duplicate_failed_key_is_not_retried(self) -> None:
        self.init_run()
        node = _MismatchNode("old")
        adapter = _RecordingAdapter()
        transaction = self.transaction(adapter)
        with self.assertRaises(TransactionFailed):
            transaction.execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="duplicate-failed",
            )
        with self.assertRaises(TransactionFailed) as ctx:
            transaction.execute(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="duplicate-failed",
            )
        self.assertIn("already recorded a FAIL", str(ctx.exception))
        self.assertEqual(node.set_calls, 1)
        self.assertEqual(len(adapter.armed), 1)
        self.assertEqual(len(adapter.rollbacks), 1)


class TestResilientCheckpointAdapter(unittest.TestCase):
    def _reference(self) -> CheckpointRef:
        return CheckpointRef(
            mode="resilient-checkpoint",
            name="cp-1",
            identity="checkpoints/cp-1.cas.h5",
        )

    def test_rollback_requires_name_and_identity_to_match(self) -> None:
        reference = self._reference()
        matching = ResilientCheckpointAdapter(
            _FakeResilientSession(_ReturnedCheckpoint("cp-1", "checkpoints/cp-1.cas.h5"))
        ).rollback(reference)
        self.assertTrue(matching.restored)
        self.assertIsNone(matching.error)

        name_only = ResilientCheckpointAdapter(
            _FakeResilientSession(_ReturnedCheckpoint("cp-1", "checkpoints/other.cas.h5"))
        ).rollback(reference)
        self.assertFalse(name_only.restored)
        self.assertIn("other.cas.h5", name_only.error)

        path_only = ResilientCheckpointAdapter(
            _FakeResilientSession(_ReturnedCheckpoint("cp-2", "checkpoints/cp-1.cas.h5"))
        ).rollback(reference)
        self.assertFalse(path_only.restored)
        self.assertIn("cp-2", path_only.error)


class TestApprovedTransactionConcurrency(_RunHarness):
    def test_concurrent_transaction_is_refused_before_write(self) -> None:
        self.init_run()
        entered = threading.Event()
        release = threading.Event()

        class _BlockingNode(_Node):
            def set_state(self, value):
                self.set_calls += 1
                entered.set()
                if not release.wait(10):
                    raise RuntimeError("test did not release the blocking write")
                self.value = value

        node = _BlockingNode("old")
        first_adapter = _RecordingAdapter()
        errors: list[BaseException] = []
        results: list[object] = []

        def run_first() -> None:
            try:
                results.append(
                    self.transaction(first_adapter).execute(
                        node,
                        "new",
                        target="solution.methods.test",
                        reason="unit test",
                        idempotency_key="concurrent-a",
                    )
                )
            except BaseException as exc:  # noqa: BLE001 - surfaced by the assertions
                errors.append(exc)

        worker = threading.Thread(target=run_first)
        try:
            worker.start()
            self.assertTrue(entered.wait(10), "first transaction never reached the write")
            second_adapter = _RecordingAdapter()
            with self.assertRaises(TransactionContention):
                self.transaction(second_adapter).execute(
                    node,
                    "other",
                    target="solution.methods.test",
                    reason="unit test",
                    idempotency_key="concurrent-b",
                )
            self.assertEqual(second_adapter.armed, [])
        finally:
            release.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(node.set_calls, 1)
        self.assertEqual(len(results), 1)


if __name__ == "__main__":
    unittest.main()
