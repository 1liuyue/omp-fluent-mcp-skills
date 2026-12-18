"""LA-1: unified L4a evidence receipt and the y+ persistence vertical slice."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "packages" / "omp-fluent-mcp" / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.l4a_artifacts import (  # noqa: E402
    L4A_RECEIPT_SCHEMA_VERSION,
    adapt_legacy_l4a_receipt,
    build_l4a_receipt,
    commit_l4a_receipt,
    read_l4a_receipt,
)
from omp_platform.yplus_audit import audit_yplus_arrays, audit_yplus_csv  # noqa: E402

FILENAME = "l4a_yplus_audit.json"
LOCATOR = f"derived/{FILENAME}"
RECEIPT_KEYS = {
    "schema_version",
    "kind",
    "producer",
    "status",
    "evidence_status",
    "confidence",
    "warnings",
    "metrics",
    "thresholds",
    "sensitivity",
    "rollback",
    "provenance",
    "result_version",
    "locator",
}


class L4aReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.run_dir = self.base / "run"
        init_run(self.run_dir, mode="post-only", decision="LA-1 receipt")

    def _persisted(self, version: str | None = None) -> dict:
        store = RunArtifactStore(self.run_dir)
        return json.loads(store.path_for(LOCATOR, version=version).read_text(encoding="utf-8"))

    def _raw_path(self, version: str | None = None) -> Path:
        return RunArtifactStore(self.run_dir).path_for(LOCATOR, version=version)

    def test_build_and_legacy_adapt_share_one_envelope_builder(self) -> None:
        result = {
            "status": "EVIDENCE-COMPLETE",
            "confidence": {"level": "MEDIUM", "limitations": ["coarse mesh"]},
            "reasons": ["limiters active"],
            "area_fraction_pct": 99.2,
            "thresholds": {"min": 30.0},
            "rollback": {"required": False, "target": None},
            "provenance": {"sources": ["yplus.csv"]},
        }
        built = build_l4a_receipt(
            result,
            kind="l4a_yplus_audit",
            producer="yplus_audit",
            thresholds=result["thresholds"],
            rollback=result["rollback"],
            provenance=result["provenance"],
            result_version="v1",
            locator="derived/l4a_yplus_audit.json",
        )
        adapted = adapt_legacy_l4a_receipt(
            result,
            "l4a_yplus_audit.json",
            kind="l4a_yplus_audit",
            producer="yplus_audit",
            result_version="v1",
        )
        self.assertEqual(built, adapted)
        self.assertEqual(set(RECEIPT_KEYS) - set(built), set())

    def test_schema_envelope_is_complete_in_memory(self) -> None:
        receipt = audit_yplus_arrays(
            [40.0, 60.0, 120.0],
            face_areas=[1.0, 1.0, 1.0],
            wall_treatment="standard-wall-fn",
        )
        self.assertTrue(RECEIPT_KEYS.issubset(receipt))
        self.assertEqual(receipt["schema_version"], L4A_RECEIPT_SCHEMA_VERSION)
        self.assertEqual(receipt["kind"], "l4a_yplus_audit")
        self.assertEqual(receipt["producer"], "yplus_audit")
        self.assertEqual(receipt["status"], receipt["evidence_status"])
        self.assertIsInstance(receipt["warnings"], list)
        self.assertIsInstance(receipt["metrics"], dict)
        self.assertIn("area_fraction_pct", receipt["metrics"])
        self.assertIn("rule", receipt["thresholds"])
        self.assertEqual(receipt["sensitivity"], {})
        self.assertIsNone(receipt["result_version"])
        self.assertIsNone(receipt["locator"])
        self.assertFalse(self._raw_path().exists())

    def test_invalid_yplus_persists_durable_fail_without_nameerror(self) -> None:
        receipt = audit_yplus_arrays(
            [1.0, float("nan"), -3.0],
            face_areas=[1.0, 1.0, 1.0],
            wall_treatment="standard-wall-fn",
            run_dir=self.run_dir,
        )
        self.assertEqual(receipt["status"], "FAIL")
        self.assertEqual(receipt["evidence_status"], "FAIL")
        self.assertEqual(receipt["confidence"]["level"], "INSUFFICIENT")
        self.assertIn("invalid", " ".join(receipt["warnings"]).lower())
        self.assertEqual(receipt["rollback"], {"required": True, "target": "L0"})
        self.assertEqual(receipt["locator"], LOCATOR)
        self.assertEqual(receipt, self._persisted())

    def test_valid_and_invalid_share_versioned_store_commit(self) -> None:
        valid = audit_yplus_arrays(
            [40.0, 60.0, 120.0],
            face_areas=[1.0, 1.0, 1.0],
            wall_treatment="standard-wall-fn",
            run_dir=self.run_dir,
        )
        invalid = audit_yplus_arrays(
            [float("inf"), 5.0],
            face_areas=[1.0, 1.0],
            wall_treatment="standard-wall-fn",
            run_dir=self.run_dir,
        )
        self.assertEqual(valid["result_version"], "v1")
        self.assertEqual(invalid["result_version"], "v2")
        current = json.loads(RunArtifactStore(self.run_dir).path_for("current.json").read_text(encoding="utf-8"))
        self.assertEqual(current["result_version"], "v2")
        self.assertEqual(current["signoff_status"], "pending-signoff")
        self.assertEqual(self._persisted("v1")["status"], "EVIDENCE-COMPLETE")
        self.assertEqual(self._persisted("v2")["status"], "FAIL")

    def test_locator_manifest_and_outputs_are_registered_once(self) -> None:
        receipt = audit_yplus_arrays([40.0, 60.0], face_areas=[1.0, 1.0], run_dir=self.run_dir)
        audit_yplus_arrays([40.0, 60.0], face_areas=[1.0, 1.0], run_dir=self.run_dir)
        self.assertEqual(receipt["locator"], LOCATOR)
        store = RunArtifactStore(self.run_dir)
        manifest = json.loads(store.path_for("manifest.json").read_text(encoding="utf-8"))
        entry = manifest["artifacts"][FILENAME.replace(".json", "")]
        self.assertEqual(entry["path"], self._raw_path("v2").relative_to(self.run_dir).as_posix())
        self.assertEqual(entry["result_version"], "v2")
        self.assertTrue(entry["sha256"])
        self.assertEqual(entry["producer"], "yplus_audit")
        outputs = json.loads(store.path_for("outputs.json").read_text(encoding="utf-8"))
        paths = [item["path"] for item in outputs["outputs"]]
        self.assertEqual(paths.count(LOCATOR), 1)
        self.assertTrue((self.base / "INDEX.md").is_file())

    def test_memory_and_persisted_envelopes_are_identical(self) -> None:
        for values in ([1.0, 40.0, 300.0], [float("nan"), 2.0]):
            with self.subTest(values=values):
                with tempfile.TemporaryDirectory() as nested:
                    run = Path(nested) / "run"
                    init_run(run, mode="post-only", decision="parity")
                    receipt = audit_yplus_arrays(values, face_areas=[1.0] * len(values), run_dir=run)
                    persisted = json.loads(RunArtifactStore(run).path_for(LOCATOR).read_text(encoding="utf-8"))
                    self.assertEqual(receipt, persisted)

    def test_csv_source_is_recorded_in_provenance(self) -> None:
        csv_path = self.base / "wall.csv"
        csv_path.write_text("yplus,area\n40,1\n60,1\n", encoding="utf-8")
        receipt = audit_yplus_csv(csv_path, area_col="area", run_dir=self.run_dir)
        self.assertEqual(receipt["provenance"]["source"], str(csv_path.resolve()))
        self.assertEqual(receipt, self._persisted())

    def test_legacy_receipt_reader_adapts_without_rewriting_run(self) -> None:
        legacy = {
            "zone": "all_walls",
            "wall_treatment": "wall_function",
            "status": "WARN",
            "reason": "old style reason",
            "confidence": {"level": "LOW", "limitations": []},
            "area_fraction_pct": {"log_law_30_to_300": 70.0},
        }
        path = self._raw_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        before = json.dumps(legacy, ensure_ascii=False, indent=2) + "\n"
        path.write_text(before, encoding="utf-8")
        modified_before = path.stat().st_mtime_ns
        manifest_path = RunArtifactStore(self.run_dir).path_for("manifest.json")
        manifest_before = manifest_path.read_text(encoding="utf-8")

        adapted = read_l4a_receipt(self.run_dir, FILENAME)
        self.assertIsNotNone(adapted)
        self.assertEqual(adapted["schema_version"], L4A_RECEIPT_SCHEMA_VERSION)
        self.assertEqual(adapted["kind"], FILENAME.replace(".json", ""))
        self.assertEqual(adapted["producer"], "legacy-L4a")
        self.assertEqual(adapted["status"], "WARN")
        self.assertEqual(adapted["warnings"], ["old style reason"])
        self.assertIn("area_fraction_pct", adapted["metrics"])
        self.assertEqual(adapted["locator"], LOCATOR)
        self.assertEqual(adapted["zone"], "all_walls")
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.assertEqual(path.stat().st_mtime_ns, modified_before)
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), manifest_before)
        self.assertFalse((self.run_dir / ".evidence" / "v2").exists())

    def test_reader_returns_committed_receipt_unchanged(self) -> None:
        receipt = audit_yplus_arrays([1.0, 2.0], face_areas=[1.0, 1.0], run_dir=self.run_dir)
        self.assertEqual(read_l4a_receipt(self.run_dir, FILENAME), receipt)

    def test_reader_returns_none_for_missing_artifact(self) -> None:
        self.assertIsNone(read_l4a_receipt(self.run_dir, "absent.json"))

    def test_confidence_is_normalized_with_explicit_limitation(self) -> None:
        missing = build_l4a_receipt(
            {"status": "FAIL"}, kind="l4a_yplus_audit", producer="yplus_audit"
        )
        self.assertEqual(missing["confidence"]["level"], "INSUFFICIENT")
        self.assertIn("producer did not declare confidence", missing["confidence"]["limitations"][0])

        empty = build_l4a_receipt(
            {"status": "EVIDENCE-COMPLETE", "confidence": {"level": "HIGH", "limitations": []}},
            kind="l4a_yplus_audit",
            producer="yplus_audit",
        )
        self.assertEqual(empty["confidence"]["level"], "HIGH")
        self.assertEqual(
            empty["confidence"]["limitations"],
            ["producer did not declare confidence limitations"],
        )

        legacy = adapt_legacy_l4a_receipt({"status": "WARN"}, FILENAME)
        self.assertEqual(legacy["confidence"]["level"], "INSUFFICIENT")
        self.assertIn("producer did not declare confidence", legacy["confidence"]["limitations"][0])

        producer = audit_yplus_arrays(
            [40.0, 60.0], face_areas=[1.0, 1.0], run_dir=self.run_dir
        )
        self.assertTrue(producer["confidence"]["limitations"])

    def test_rejected_payload_leaves_current_version_unchanged(self) -> None:
        audit_yplus_arrays([1.0, 2.0], face_areas=[1.0, 1.0], run_dir=self.run_dir)
        store = RunArtifactStore(self.run_dir)
        current_path = store.path_for("current.json")
        manifest_path = store.path_for("manifest.json")
        current_before = current_path.read_text(encoding="utf-8")
        manifest_before = manifest_path.read_text(encoding="utf-8")
        artifact_before = self._raw_path("v1").read_bytes()

        bad = build_l4a_receipt(
            {"status": "FAIL"},
            kind="l4a_yplus_audit",
            producer="yplus_audit",
            metrics={"non_finite": float("nan")},
        )
        with self.assertRaises(ValueError):
            commit_l4a_receipt(bad, self.run_dir, FILENAME)

        self.assertEqual(current_path.read_text(encoding="utf-8"), current_before)
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), manifest_before)
        self.assertEqual(self._raw_path("v1").read_bytes(), artifact_before)
        self.assertFalse(self._raw_path("v2").exists())


if __name__ == "__main__":
    unittest.main()
