"""Final Evidence Store contract closure (ES-4): guard, mutation and integration.

The guard tests prove that every run-bound producer is covered and that a
reintroduced direct write fails closed. The integration tests drive the public
producer seams — L4a, error and operation receipts — and assert that version,
manifest/current, receipt identity and legacy read-only behaviour come from the
one Store commit path.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
for _path in (ROOT, SCRIPTS, ROOT / "scripts", ROOT / "packages" / "omp-fluent-mcp" / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import check_architecture_contracts as contracts  # noqa: E402
from init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.l4a_artifacts import (  # noqa: E402
    build_l4a_receipt,
    commit_l4a_receipt,
    read_l4a_receipt,
)
from pyfluent_mcp_compat.error_receipt import (  # noqa: E402
    error_envelope,
    persist_error_receipt,
    recovery_directive,
)
from pyfluent_mcp_compat.receipts import persist_operation_receipt  # noqa: E402

_L4A_LOCATOR = "derived/l4a_yplus_audit.json"


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class DirectWriteGuardClosureTest(unittest.TestCase):
    def test_run_bound_producer_inventory_is_complete(self) -> None:
        for relative in contracts.RUN_BOUND_PRODUCERS:
            self.assertTrue((ROOT / relative).is_file(), relative)

    def test_workspace_guard_passes(self) -> None:
        self.assertEqual(contracts.check(ROOT), [])

    def test_reintroduced_direct_write_fails_the_guard(self) -> None:
        source = (ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "l4a_artifacts.py").read_text(encoding="utf-8")
        mutated = source.replace(
            "    store = RunArtifactStore(run_dir)\n    locator = f\"derived/{filename}\"\n",
            "    store = RunArtifactStore(run_dir)\n"
            "    locator = f\"derived/{filename}\"\n"
            "    (Path(run_dir) / \"derived\" / \"leak.json\").write_text(\"{}\", encoding=\"utf-8\")\n",
            1,
        )
        self.assertNotEqual(mutated, source)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for relative in (
                "packages/omp-fluent-mcp/src/omp_platform/guarded_run.py",
                "packages/omp-fluent-mcp/src/omp_platform/transcript_core.py",
                "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/tool_flux.py",
            ):
                target = base / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / relative, target)
            target = base / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "l4a_artifacts.py"
            target.write_text(mutated, encoding="utf-8")
            problems = contracts.check(base)
        self.assertIn(
            "run-artifact-direct-write", [item["rule"] for item in problems]
        )

    def test_reintroduced_exclusive_open_fails_the_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "producer.py").write_text(
                "def emit(target):\n"
                "    with target.open('x', encoding='utf-8') as handle:\n"
                "        handle.write('{}')\n",
                encoding="utf-8",
            )
            report = contracts.report_run_artifact_direct_writes(
                base, paths=("producer.py",), bootstrap_files=set()
            )
        self.assertEqual(len(report["bypasses"]), 1)
        self.assertEqual(report["bypasses"][0]["message"], "open bypasses RunArtifactStore")

    def test_portable_marker_alone_does_not_exempt_a_producer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "producer.py").write_text(
                "# omp-portable-adapter: claims portability\n"
                "target.write_text('{}')\n",
                encoding="utf-8",
            )
            report = contracts.report_run_artifact_direct_writes(
                base, paths=("producer.py",), bootstrap_files=set()
            )
        self.assertEqual(len(report["bypasses"]), 1)
        self.assertEqual(report["portable_adapters"], [])

    def test_bootstrap_and_portable_exceptions_stay_explicit(self) -> None:
        report = contracts.report_run_artifact_direct_writes(ROOT)
        self.assertEqual(report["bypasses"], [])
        self.assertEqual(
            {Path(item["file"]).name for item in report["bootstrap"]}, {"init_run.py"}
        )
        portable = {Path(item["file"]).as_posix() for item in report["portable_adapters"]}
        self.assertTrue(portable)
        self.assertTrue(
            all(
                any(item.endswith(name) for name in contracts.PORTABLE_ADAPTER_FILES)
                for item in portable
            )
        )

    def test_new_store_consumer_with_a_direct_write_fails_the_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "packages" / "omp-fluent-mcp" / "src" / "omp_platform").mkdir(parents=True)
            (base / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "new_producer.py").write_text(
                "from .evidence_io import RunArtifactStore\n\n"
                "def emit(run_dir):\n"
                "    RunArtifactStore(run_dir).path_for('derived/x.json')\n"
                "    (run_dir / 'leak.json').write_text('{}', encoding='utf-8')\n",
                encoding="utf-8",
            )
            problems = contracts.check_producer_inventory(base)
        offending = [item for item in problems if Path(item["file"]).name == "new_producer.py"]
        self.assertEqual([item["rule"] for item in offending], ["producer-inventory"])


class EvidenceStoreClosureTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "run"
        init_run(self.run_dir, mode="post-only", decision="evidence store closure")
        self.ephemeral = self.base / "ephemeral"
        patcher = patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(self.ephemeral)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _audit(self, round_number: int) -> dict:
        return commit_l4a_receipt(
            build_l4a_receipt(
                {"status": "EVIDENCE-COMPLETE", "round": round_number},
                kind="l4a-yplus-audit",
                producer="audit_yplus_distribution",
            ),
            self.run_dir,
            "l4a_yplus_audit.json",
        )

    def _error(self) -> dict:
        return persist_error_receipt(
            error_envelope(
                error_code="probe_failed",
                message="probe returned no rows",
                error_class="probe",
                recovery=recovery_directive("retry", retryable=True),
                tool="audit_yplus_distribution",
            ),
            run_dir=str(self.run_dir),
        )

    def test_versions_manifest_current_and_receipts_share_one_seam(self) -> None:
        first = self._audit(1)
        first_bytes = (self.run_dir / ".evidence" / "v1" / "evidence" / "l4a_yplus_audit.json").read_bytes()
        second = self._audit(2)

        self.assertEqual((first["result_version"], second["result_version"]), ("v1", "v2"))
        self.assertEqual(
            (self.run_dir / ".evidence" / "v1" / "evidence" / "l4a_yplus_audit.json").read_bytes(),
            first_bytes,
        )

        error = self._error()
        self.assertFalse(error["ephemeral"])
        self.assertTrue(error["receipt"].startswith(".evidence/v2/receipts/"), error["receipt"])

        operation = persist_operation_receipt(
            self.run_dir, "run_code", {"stdout": "ok", "status": "ok"}
        )
        operation_path = Path(operation)
        self.assertEqual(operation_path.parent, self.run_dir / ".evidence" / "v2" / "receipts")
        operation_payload = _load_json(operation_path)
        self.assertEqual(operation_payload["tool"], "run_code")
        self.assertFalse(operation_payload["ephemeral"])

        current = _load_json(self.run_dir / ".evidence" / "current.json")
        self.assertEqual(current["result_version"], "v2")
        manifest = _load_json(self.run_dir / ".evidence" / "manifest.json")
        self.assertEqual(manifest["current"]["result_version"], "v2")
        self.assertEqual(manifest["artifacts"]["l4a_yplus_audit"]["result_version"], "v2")
        for receipt_id in (error["receipt_id"], operation_payload["receipt_id"]):
            self.assertEqual(
                manifest["artifacts"][receipt_id]["path"],
                f".evidence/v2/receipts/{receipt_id}.json",
            )
        outputs = {
            item["path"]
            for item in _load_json(self.run_dir / ".evidence" / "outputs.json")["outputs"]
        }
        self.assertIn(_L4A_LOCATOR, outputs)
        self.assertIn(f".evidence/v2/receipts/{operation_payload['receipt_id']}.json", outputs)

    def test_operation_receipt_outside_a_run_is_ephemeral(self) -> None:
        outside = self.base / "scratch"
        outside.mkdir()
        path = Path(persist_operation_receipt(outside, "run_code", {"stdout": "tmp"}))
        self.assertEqual(path.parent, self.ephemeral)
        payload = _load_json(path)
        self.assertTrue(payload["ephemeral"])
        self.assertEqual(payload["tool"], "run_code")

    def test_legacy_run_is_read_only_for_commits_and_receipts(self) -> None:
        legacy = self.base / "legacy"
        (legacy / "derived").mkdir(parents=True)
        (legacy / "run.json").write_text('{"schema_version": 3}', encoding="utf-8")
        artifact = legacy / "derived" / "l4a_yplus_audit.json"
        artifact.write_text(
            json.dumps({"status": "EVIDENCE-COMPLETE", "stats": {"rows": 3}}),
            encoding="utf-8",
        )
        before = {path: path.read_bytes() for path in legacy.rglob("*") if path.is_file()}

        receipt = read_l4a_receipt(legacy, "l4a_yplus_audit.json")
        self.assertEqual(receipt["status"], "EVIDENCE-COMPLETE")
        self.assertEqual(receipt["producer"], "legacy-L4a")

        with self.assertRaises(ValueError):
            self._audit_legacy(legacy)
        with self.assertRaises(ValueError):
            RunArtifactStore(legacy).commit_artifact(
                "derived/new.json", {"n": 1}, canonical_id="new"
            )
        path = Path(persist_operation_receipt(legacy, "run_code", {"stdout": "legacy"}))
        self.assertEqual(path.parent, self.ephemeral)
        self.assertTrue(_load_json(path)["ephemeral"])

        after = {path: path.read_bytes() for path in legacy.rglob("*") if path.is_file()}
        self.assertEqual(after, before)
        self.assertFalse((legacy / ".evidence").exists())

    @staticmethod
    def _audit_legacy(legacy: Path) -> dict:
        return commit_l4a_receipt(
            build_l4a_receipt(
                {"status": "EVIDENCE-COMPLETE"},
                kind="l4a-yplus-audit",
                producer="audit_yplus_distribution",
            ),
            legacy,
            "l4a_yplus_audit.json",
        )


if __name__ == "__main__":
    unittest.main()
