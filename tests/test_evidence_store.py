"""Public-interface tests for typed artifact reads and atomic artifact commits (ES-1)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from init_run import init_run  # noqa: E402
from omp_platform import figure_pipeline as fp  # noqa: E402
from omp_platform.evidence_io import ArtifactRead, RunArtifactStore  # noqa: E402


def _init_run(base: Path, name: str = "run") -> Path:
    run_dir = base / name
    init_run(run_dir, mode="post-only", decision="evidence store")
    return run_dir


def _legacy_run(base: Path) -> Path:
    run_dir = base / "legacy"
    run_dir.mkdir()
    (run_dir / "run.json").write_text(
        json.dumps({"schema": "run-layout/1", "legacy": True}), encoding="utf-8"
    )
    return run_dir


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class TypedReadTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.store = RunArtifactStore(_init_run(self.base))

    def test_read_json_returns_data_and_locator(self) -> None:
        self.store.write_json("derived/sample.json", {"a": 1, "b": [True, None]})
        result = self.store.read_json("derived/sample.json")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, ArtifactRead.OK)
        self.assertEqual(result.data, {"a": 1, "b": [True, None]})
        self.assertEqual(result.path, "derived/sample.json")

    def test_read_json_reports_missing_empty_invalid_and_non_finite(self) -> None:
        missing = self.store.read_json("derived/absent.json")
        self.assertEqual(missing.status, ArtifactRead.MISSING)
        self.assertIsNone(missing.data)

        self.store.write_text_atomic("derived/empty.json", "")
        self.assertEqual(self.store.read_json("derived/empty.json").status, ArtifactRead.EMPTY)

        self.store.write_text_atomic("derived/bad.json", "{not json")
        bad = self.store.read_json("derived/bad.json")
        self.assertEqual(bad.status, ArtifactRead.INVALID_JSON)
        self.assertIsNotNone(bad.error)

        self.store.write_text_atomic("derived/nan.json", '{"x": NaN}')
        self.assertEqual(self.store.read_json("derived/nan.json").status, ArtifactRead.NON_FINITE)
        self.store.write_text_atomic("derived/overflow.json", '{"x": 1e999}')
        self.assertEqual(self.store.read_json("derived/overflow.json").status, ArtifactRead.NON_FINITE)

    def test_read_jsonl_returns_records_and_statuses(self) -> None:
        self.store.append_jsonl("derived/records.jsonl", {"n": 1})
        self.store.append_jsonl("derived/records.jsonl", {"n": 2})
        result = self.store.read_jsonl("derived/records.jsonl")
        self.assertEqual(result.status, ArtifactRead.OK)
        self.assertEqual(result.data, [{"n": 1}, {"n": 2}])

        self.store.write_text_atomic("derived/blank.jsonl", "\n  \n")
        self.assertEqual(self.store.read_jsonl("derived/blank.jsonl").status, ArtifactRead.EMPTY)
        self.store.write_text_atomic("derived/bad.jsonl", '{"a": 1}\n{oops}\n')
        self.assertEqual(self.store.read_jsonl("derived/bad.jsonl").status, ArtifactRead.INVALID_JSON)
        self.store.write_text_atomic("derived/nan.jsonl", '{"a": Infinity}\n')
        self.assertEqual(self.store.read_jsonl("derived/nan.jsonl").status, ArtifactRead.NON_FINITE)

    def test_read_text_returns_text_and_statuses(self) -> None:
        self.store.write_text_atomic("derived/note.txt", "hello")
        self.assertEqual(self.store.read_text("derived/note.txt").data, "hello")
        self.assertEqual(self.store.read_text("derived/absent.txt").status, ArtifactRead.MISSING)
        self.store.write_text_atomic("derived/blank.txt", "")
        self.assertEqual(self.store.read_text("derived/blank.txt").status, ArtifactRead.EMPTY)

        target = self.store.path_for("derived/binary.txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\xff\xfe")
        self.assertEqual(self.store.read_text("derived/binary.txt").status, ArtifactRead.INVALID_ENCODING)

    def test_typed_reads_report_path_escape_without_raising(self) -> None:
        for reader in (self.store.read_json, self.store.read_jsonl, self.store.read_text):
            for bad in ("../outside.json", str(self.base / "outside.json")):
                result = reader(bad)
                self.assertEqual(result.status, ArtifactRead.PATH_ESCAPE, (reader.__name__, bad))
                self.assertIsNone(result.data)


class CommitArtifactTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = _init_run(self.base)
        self.store = RunArtifactStore(self.run_dir)

    def test_commit_writes_registers_and_returns_locator_and_digest(self) -> None:
        committed = self.store.commit_artifact(
            "derived/committed.json",
            {"value": 7},
            canonical_id="committed",
            kind="report",
            step="post_process",
            producer="test",
            sources=["case/source.cas.h5"],
            metric_ids=["m1"],
        )
        self.assertEqual(committed["path"], "derived/committed.json")
        self.assertEqual(committed["result_version"], "v1")
        self.assertEqual(committed["canonical_id"], "committed")

        physical = self.run_dir / committed["physical_path"]
        self.assertEqual(
            physical, self.run_dir / ".evidence" / "v1" / "evidence" / "committed.json"
        )
        self.assertEqual(_load_json(physical), {"value": 7})
        digest = hashlib.sha256(physical.read_bytes()).hexdigest()
        self.assertEqual(committed["sha256"], digest)

        entry = _load_json(self.run_dir / ".evidence" / "manifest.json")["artifacts"]["committed"]
        self.assertEqual(entry["sha256"], digest)
        self.assertEqual(entry["result_version"], "v1")
        self.assertEqual(entry["path"], ".evidence/v1/evidence/committed.json")
        self.assertEqual(entry["producer"], "test")

        outputs = _load_json(self.run_dir / ".evidence" / "outputs.json")["outputs"]
        self.assertTrue(any(item["path"] == "derived/committed.json" for item in outputs))
        self.assertEqual(self.store.outputs[-1]["path"], "derived/committed.json")

    def test_commit_preserves_current_version_and_can_allocate_a_new_one(self) -> None:
        first = self.store.commit_artifact("derived/a.json", {"n": 1}, canonical_id="a")
        second = self.store.commit_artifact("derived/a.json", {"n": 2}, canonical_id="a")
        self.assertEqual(first["result_version"], "v1")
        self.assertEqual(second["result_version"], "v1")
        self.assertEqual(_load_json(self.run_dir / first["physical_path"]), {"n": 2})

        newer = self.store.commit_artifact(
            "derived/a.json", {"n": 3}, canonical_id="a", new_version=True
        )
        self.assertEqual(newer["result_version"], "v2")
        current = _load_json(self.run_dir / ".evidence" / "current.json")
        self.assertEqual(current["result_version"], "v2")
        self.assertEqual(_load_json(self.run_dir / first["physical_path"]), {"n": 2})
        self.assertEqual(_load_json(self.run_dir / newer["physical_path"]), {"n": 3})

    def test_commit_rejects_old_version_and_path_escape(self) -> None:
        with self.assertRaises(ValueError):
            self.store.commit_artifact("derived/a.json", {}, canonical_id="a", version="v0")
        with self.assertRaises(ValueError):
            self.store.commit_artifact("../escape.json", {}, canonical_id="escape")

    def test_failed_artifact_write_leaves_current_version_unchanged(self) -> None:
        before = _load_json(self.run_dir / ".evidence" / "current.json")
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")
        with self.assertRaises(ValueError):
            self.store.commit_artifact(
                "derived/nan.json",
                {"value": float("nan")},
                canonical_id="nan",
                new_version=True,
            )
        after = _load_json(self.run_dir / ".evidence" / "current.json")
        self.assertEqual(after["result_version"], before["result_version"])
        self.assertEqual(after["result_version"], "v1")
        self.assertFalse((self.run_dir / ".evidence" / "v2").exists())
        manifest_after = _load_json(self.run_dir / ".evidence" / "manifest.json")
        self.assertEqual(manifest_after["artifacts"], manifest_before["artifacts"])

    def test_commit_fails_closed_when_outputs_json_is_corrupted(self) -> None:
        outputs_path = self.run_dir / ".evidence" / "outputs.json"
        corruptions = ("{ this is not json", '{"outputs": [], "bad": NaN}', "")
        for corrupted in corruptions:
            with self.subTest(corrupted=corrupted):
                outputs_path.write_text(corrupted, encoding="utf-8")
                manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")
                with self.assertRaises(ValueError):
                    self.store.commit_artifact("derived/x.json", {"n": 1}, canonical_id="x")
                self.assertEqual(outputs_path.read_text(encoding="utf-8"), corrupted)
                manifest_after = _load_json(self.run_dir / ".evidence" / "manifest.json")
                self.assertEqual(manifest_after["artifacts"], manifest_before["artifacts"])

    def test_commit_writes_text_and_jsonl_formats(self) -> None:
        text = self.store.commit_artifact(
            "derived/note.txt", "plain", canonical_id="note", format="text"
        )
        self.assertEqual((self.run_dir / text["physical_path"]).read_text(encoding="utf-8"), "plain")
        lines = self.store.commit_artifact(
            "derived/lines.jsonl", [{"n": 1}, {"n": 2}], canonical_id="lines", format="jsonl"
        )
        self.assertEqual(
            self.store.read_jsonl("derived/lines.jsonl").data, [{"n": 1}, {"n": 2}]
        )
        self.assertEqual((self.run_dir / lines["physical_path"]).is_file(), True)

    def test_legacy_run_stays_read_only(self) -> None:
        legacy = _legacy_run(self.base)
        store = RunArtifactStore(legacy)
        self.assertTrue(store.layout.legacy)
        with self.assertRaises(ValueError):
            store.commit_artifact("derived/a.json", {"n": 1}, canonical_id="a")
        with self.assertRaises(ValueError):
            store.promote_version("v2", self.base / "c.h5", self.base / "d.h5")

        (legacy / "derived").mkdir()
        (legacy / "derived" / "a.json").write_text('{"n": 1}', encoding="utf-8")
        self.assertEqual(store.read_json("derived/a.json").data, {"n": 1})


class _Proc:
    returncode = 0
    stdout = ""
    stderr = ""


class FigureSpecCommitTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_figure_spec_write_goes_through_commit_artifact(self) -> None:
        run_dir = _init_run(self.base)
        out_dir = run_dir / "results" / "v1" / "figures"
        out_dir.mkdir(parents=True, exist_ok=True)
        spec = {
            "output": "figure.png",
            "panels": [{"kind": "visual", "layers": [{"type": "contour", "cmap": "viridis"}]}],
            "dpi": 300,
        }
        recommend = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        with patch.object(fp.subprocess, "run", return_value=_Proc()), patch.object(
            fp, "critique_figure", return_value=recommend
        ), patch.object(fp, "_acceptance_status", return_value={"submission_ready": False}), patch.object(
            fp, "_figure_qc_status", return_value={"submission_ready": False}
        ), patch.object(fp, "write_human_summary"), patch.object(fp, "upsert_run_index"):
            result = fp.compose_publication_figure(
                spec=spec, out_dir=str(out_dir), journal="nature_double", max_autofix=0
            )

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(len(result["committed_specs"]), 1)
        committed = result["committed_specs"][0]
        self.assertEqual(committed["path"], "figures/figure_spec_round0.json")
        self.assertEqual(committed["result_version"], "v1")
        self.assertTrue((run_dir / committed["physical_path"]).is_file())

        manifest = _load_json(run_dir / ".evidence" / "manifest.json")
        self.assertIn("figure_spec_round0", manifest["artifacts"])
        self.assertEqual(manifest["artifacts"]["figure_spec_round0"]["sha256"], committed["sha256"])
        outputs = _load_json(run_dir / ".evidence" / "outputs.json")["outputs"]
        self.assertTrue(any(item["path"] == "figures/figure_spec_round0.json" for item in outputs))


if __name__ == "__main__":
    unittest.main()
