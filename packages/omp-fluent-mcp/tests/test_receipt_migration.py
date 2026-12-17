"""Public-interface tests for migrated MCP measurement receipts and ephemeral exclusion (ES-2)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, SCRIPTS, SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.run_index import rebuild_run_index  # noqa: E402
from pyfluent_mcp_compat.receipts import persist_measurement  # noqa: E402


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MeasurementReceiptMigrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.ephemeral_dir = self.base / "ephemeral"

    def test_measurement_without_run_is_explicitly_ephemeral(self) -> None:
        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(self.ephemeral_dir)}):
            first = persist_measurement(
                None, "get_field_data", {"status": "ok", "value": 2.5}
            )
            replay = persist_measurement(
                None, "get_field_data", {"status": "ok", "value": 2.5}
            )
        self.assertTrue(first["ephemeral"])
        self.assertEqual(first["receipt_id"], replay["receipt_id"])
        target = Path(first["receipt"])
        self.assertTrue(target.is_relative_to(self.ephemeral_dir))
        self.assertTrue(target.is_file())
        payload = _load_json(target)
        self.assertTrue(payload["ephemeral"])
        self.assertEqual(payload["tool"], "get_field_data")
        self.assertEqual(payload["value"], 2.5)
        self.assertEqual(len(list(self.ephemeral_dir.glob("*.json"))), 1)

    def test_formal_receipt_and_index_survive_ephemeral_cleanup(self) -> None:
        runs_dir = self.base / "runs"
        runs_dir.mkdir()
        run_dir = runs_dir / "case80-check-1214-1200"
        init_run(run_dir, mode="post-only", decision="measurement receipt migration")
        formal = persist_measurement(
            str(run_dir), "get_field_data", {"status": "ok", "value": 1.25}
        )
        self.assertFalse(formal["ephemeral"])
        self.assertTrue((run_dir / formal["receipt"]).is_file())
        self.assertFalse((run_dir / "receipts").exists())
        receipt_file = run_dir / formal["receipt"]
        formal_bytes = receipt_file.read_bytes()
        formal_digest = _digest(receipt_file)

        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(self.ephemeral_dir)}):
            ephemeral = persist_measurement(
                None, "get_monitors", {"status": "ok", "tail": 3}
            )
        self.assertTrue(ephemeral["ephemeral"])
        self.assertNotEqual(ephemeral["receipt_id"], formal["receipt_id"])

        index = rebuild_run_index(runs_dir)
        index_text = index.read_text(encoding="utf-8")
        self.assertIn(run_dir.name, index_text)
        self.assertNotIn(ephemeral["receipt_id"], index_text)

        manifest = _load_json(run_dir / ".evidence" / "manifest.json")
        self.assertIn(formal["receipt_id"], manifest["artifacts"])
        self.assertNotIn(ephemeral["receipt_id"], manifest["artifacts"])
        self.assertEqual(manifest["artifacts"][formal["receipt_id"]]["sha256"], formal_digest)
        outputs = _load_json(run_dir / ".evidence" / "outputs.json")["outputs"]
        self.assertTrue(any(item["path"] == formal["receipt"] for item in outputs))
        self.assertEqual(len(outputs), 1)

        shutil.rmtree(self.ephemeral_dir)
        self.assertFalse(self.ephemeral_dir.exists())
        self.assertEqual(receipt_file.read_bytes(), formal_bytes)
        self.assertEqual(_digest(receipt_file), formal_digest)
        self.assertEqual(
            _load_json(run_dir / ".evidence" / "manifest.json")["artifacts"][formal["receipt_id"]]["sha256"],
            formal_digest,
        )
        replay = persist_measurement(
            str(run_dir), "get_field_data", {"status": "ok", "value": 1.25}
        )
        self.assertEqual(replay["receipt_id"], formal["receipt_id"])
        self.assertEqual(receipt_file.read_bytes(), formal_bytes)

    def test_legacy_run_rejects_measurement_receipt_without_root_write(self) -> None:
        legacy = self.base / "legacy"
        legacy.mkdir()
        (legacy / "run.json").write_text("{}", encoding="utf-8")
        result = persist_measurement(
            str(legacy), "get_field_data", {"status": "ok", "value": 1}
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "receipt_write_failed")
        self.assertFalse((legacy / "receipts").exists())
        self.assertEqual([item.name for item in legacy.iterdir()], ["run.json"])


if __name__ == "__main__":
    unittest.main()
