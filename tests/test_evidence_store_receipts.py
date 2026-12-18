"""Public-interface tests for versioned receipt commits and atomic bootstrapping (ES-2)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks import init_run as init_run_module  # noqa: E402
from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import (  # noqa: E402
    ReceiptConflictError,
    RunArtifactStore,
    ephemeral_receipt_dir,
)

CONTROL_FILES = (
    "run.json",
    "gates.json",
    "outputs.json",
    "events.jsonl",
    "current.json",
    "manifest.json",
)


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _init(base: Path, name: str = "run") -> Path:
    run_dir = base / name
    init_run(run_dir, mode="post-only", decision="receipt store contract")
    return run_dir


class CommitReceiptTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.run_dir = _init(self.base)
        self.store = RunArtifactStore(self.run_dir)

    def test_receipt_has_stable_id_versioned_path_and_registrations(self) -> None:
        payload = {"status": "ok", "value": 1.5, "results": {"inlet": {"finite_count": 2}}}
        first = self.store.commit_receipt(
            payload, tool="get_field_data", producer="get_field_data", step="measurement"
        )
        receipt_id = first["receipt_id"]
        expected = f".evidence/v1/receipts/{receipt_id}.json"
        self.assertEqual(first["path"], expected)
        self.assertEqual(first["physical_path"], expected)
        self.assertEqual(first["result_version"], "v1")
        self.assertFalse(first["ephemeral"])
        self.assertFalse(first["duplicate"])
        physical = self.run_dir / expected
        self.assertEqual(physical, self.run_dir / ".evidence" / "v1" / "receipts" / f"{receipt_id}.json")
        self.assertEqual(first["sha256"], _digest(physical))

        body = _load_json(physical)
        self.assertEqual(body["tool"], "get_field_data")
        self.assertEqual(body["receipt_id"], receipt_id)
        self.assertEqual(body["value"], 1.5)
        self.assertFalse(body["ephemeral"])

        manifest = _load_json(self.run_dir / ".evidence" / "manifest.json")
        entry = manifest["artifacts"][receipt_id]
        self.assertEqual(entry["kind"], "receipt")
        self.assertEqual(entry["path"], expected)
        self.assertEqual(entry["sha256"], first["sha256"])
        self.assertEqual(entry["result_version"], "v1")
        self.assertEqual(entry["producer"], "get_field_data")

        outputs = _load_json(self.run_dir / ".evidence" / "outputs.json")["outputs"]
        matching = [item for item in outputs if item["path"] == expected]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["sources"], [])

        replay = RunArtifactStore(self.run_dir).commit_receipt(
            payload, tool="get_field_data", producer="get_field_data", step="measurement"
        )
        self.assertEqual(replay["receipt_id"], receipt_id)
        self.assertEqual(replay["path"], expected)
        self.assertTrue(replay["duplicate"])
        self.assertEqual(replay["sha256"], first["sha256"])
        self.assertEqual(physical.read_bytes(), (self.run_dir / replay["path"]).read_bytes())
        self.assertEqual(
            len(_load_json(self.run_dir / ".evidence" / "outputs.json")["outputs"]), 1
        )

    def test_duplicate_submission_never_overwrites_original_evidence(self) -> None:
        first = self.store.commit_receipt({"status": "ok", "value": 3}, tool="get_monitors")
        physical = self.run_dir / first["path"]
        original = physical.read_bytes()
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")
        outputs_before = _load_json(self.run_dir / ".evidence" / "outputs.json")

        second = self.store.commit_receipt({"status": "ok", "value": 3}, tool="get_monitors")
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["receipt_id"], first["receipt_id"])
        self.assertEqual(second["path"], first["path"])
        self.assertEqual(physical.read_bytes(), original)
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json"), manifest_before
        )
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "outputs.json"), outputs_before
        )

    def test_conflicting_content_for_same_receipt_id_returns_structured_error(self) -> None:
        first = self.store.commit_receipt(
            {"status": "ok", "value": 1},
            tool="compute_boundary_flux",
            receipt_id="boundary-flux-receipt",
        )
        physical = self.run_dir / first["path"]
        original = physical.read_bytes()
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")
        outputs_before = _load_json(self.run_dir / ".evidence" / "outputs.json")

        with self.assertRaises(ReceiptConflictError) as caught:
            self.store.commit_receipt(
                {"status": "ok", "value": 2},
                tool="compute_boundary_flux",
                receipt_id="boundary-flux-receipt",
            )
        error = caught.exception.error
        self.assertEqual(error["status"], "error")
        self.assertEqual(error["error_code"], "receipt_conflict")
        self.assertEqual(error["receipt_id"], "boundary-flux-receipt")
        self.assertEqual(error["existing_path"], first["path"])
        self.assertEqual(physical.read_bytes(), original)
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json"), manifest_before
        )
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "outputs.json"), outputs_before
        )

    def test_receipts_follow_current_result_version_and_duplicate_keeps_version(self) -> None:
        first = self.store.commit_receipt({"status": "ok", "value": 1}, tool="get_field_data")
        self.store.layout.create_version("v2")
        self.store.layout.write_current("v2", signoff_status="pending-signoff")
        second = self.store.commit_receipt({"status": "ok", "value": 2}, tool="get_field_data")
        self.assertEqual(second["result_version"], "v2")
        self.assertEqual(
            second["path"], f".evidence/v2/receipts/{second['receipt_id']}.json"
        )
        self.assertTrue((self.run_dir / second["path"]).is_file())

        replay = self.store.commit_receipt({"status": "ok", "value": 1}, tool="get_field_data")
        self.assertTrue(replay["duplicate"])
        self.assertEqual(replay["path"], first["path"])
        self.assertEqual(replay["result_version"], "v1")
        self.assertFalse(
            (self.run_dir / ".evidence" / "v2" / "receipts" / f"{first['receipt_id']}.json").exists()
        )

    def test_non_finite_payload_creates_no_receipt_evidence(self) -> None:
        with self.assertRaises(ValueError):
            self.store.commit_receipt(
                {"status": "ok", "value": float("nan")}, tool="get_field_data"
            )
        receipts = self.run_dir / ".evidence" / "v1" / "receipts"
        self.assertEqual(list(receipts.glob("*.json")), [])
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json")["artifacts"], {}
        )
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "outputs.json")["outputs"], []
        )

    def test_legacy_run_stays_read_only(self) -> None:
        legacy = self.base / "legacy"
        legacy.mkdir()
        (legacy / "run.json").write_text("{}", encoding="utf-8")
        store = RunArtifactStore(legacy)
        self.assertTrue(store.layout.legacy)
        with self.assertRaises(ValueError):
            store.commit_receipt({"status": "ok"}, tool="get_field_data")
        self.assertFalse((legacy / "receipts").exists())
        self.assertFalse((legacy / ".evidence").exists())

    def test_ephemeral_receipt_is_marked_and_not_registered_in_run(self) -> None:
        ephemeral_root = self.base / "ephemeral"
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")
        outputs_before = _load_json(self.run_dir / ".evidence" / "outputs.json")
        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(ephemeral_root)}):
            committed = self.store.commit_receipt(
                {"status": "ok", "value": 4}, tool="get_monitors", ephemeral=True
            )
            self.assertTrue(committed["ephemeral"])
            self.assertEqual(ephemeral_receipt_dir(), ephemeral_root)
        target = Path(committed["path"])
        self.assertTrue(target.is_relative_to(ephemeral_root))
        self.assertTrue(target.is_file())
        body = _load_json(target)
        self.assertTrue(body["ephemeral"])
        self.assertEqual(body["tool"], "get_monitors")
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json"), manifest_before
        )
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "outputs.json"), outputs_before
        )
        self.assertFalse(
            (self.run_dir / ".evidence" / "v1" / "receipts" / f"{committed['receipt_id']}.json").exists()
        )


class AtomicBootstrapTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()

    def test_new_run_has_six_control_files_and_readme_without_temp_residue(self) -> None:
        run_dir = self.base / "run"
        init_run(run_dir, mode="fresh-solve", decision="atomic bootstrap")
        evidence = run_dir / ".evidence"
        for name in CONTROL_FILES:
            self.assertTrue((evidence / name).is_file(), name)
        self.assertTrue((run_dir / "README.md").is_file())
        for name in ("run.json", "gates.json", "outputs.json", "current.json", "manifest.json"):
            self.assertIsInstance(_load_json(evidence / name), dict)
        self.assertIsInstance(
            json.loads((evidence / "events.jsonl").read_text(encoding="utf-8").splitlines()[0]),
            dict,
        )
        self.assertEqual(list(run_dir.rglob("*.tmp")), [])

    def test_failure_after_partial_replaces_rolls_back_all_control_files(self) -> None:
        run_dir = self.base / "failed"
        real_replace = os.replace

        def failing_replace(source, destination):
            if Path(destination).name == "README.md":
                raise OSError("injected bootstrap failure")
            return real_replace(source, destination)

        with patch.object(init_run_module.os, "replace", side_effect=failing_replace):
            with self.assertRaises(OSError):
                init_run(run_dir, mode="audit", decision="atomic bootstrap failure")

        for name in CONTROL_FILES:
            self.assertFalse((run_dir / ".evidence" / name).exists(), name)
        self.assertFalse((run_dir / "README.md").exists())
        self.assertEqual(list(run_dir.rglob("*.tmp")), [])

        summary = init_run(run_dir, mode="audit", decision="atomic bootstrap retry")
        self.assertEqual(summary["status"], "ok")
        self.assertTrue((run_dir / ".evidence" / "run.json").is_file())

    def test_directory_at_control_file_path_fails_closed_without_partial_set(self) -> None:
        run_dir = self.base / "blocked"
        (run_dir / ".evidence" / "gates.json").mkdir(parents=True)
        with self.assertRaises(OSError):
            init_run(run_dir, mode="audit", decision="blocked bootstrap")
        for name in CONTROL_FILES:
            path = run_dir / ".evidence" / name
            if name == "gates.json":
                self.assertTrue(path.is_dir())
            else:
                self.assertFalse(path.exists(), name)
        self.assertFalse((run_dir / "README.md").exists())


if __name__ == "__main__":
    unittest.main()
