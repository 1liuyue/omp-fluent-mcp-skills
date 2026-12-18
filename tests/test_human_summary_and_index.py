"""Human Summary and run-index contracts for new, legacy and historical runs."""
from __future__ import annotations

import hashlib
import json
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

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
import omp_platform.human_summary as human_summary  # noqa: E402
from omp_platform.human_summary import (  # noqa: E402
    SECTION_TITLES,
    refresh_human_views,
    render_human_summary,
    write_human_summary,
)
from omp_platform.run_index import (  # noqa: E402
    OVERRIDES_NAME,
    rebuild_run_index,
    upsert_run_index,
)


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _new_run(base: Path, name: str, *, mode: str, created: str) -> Path:
    run_dir = base / name
    init_run(run_dir, mode=mode, decision=f"evidence summary for {name}")
    store = RunArtifactStore(run_dir)
    run = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    run["created_utc"] = created
    store.write_json("run.json", run)
    return run_dir


def _legacy_run(base: Path, name: str, *, created: str, verdict: str) -> Path:
    run_dir = base / name
    run_dir.mkdir(parents=True)
    _write_json(run_dir / "run.json", {
        "schema_version": 3,
        "run_id": name,
        "created_utc": created,
        "mode": "post-only",
        "objective": {"decision": "legacy evidence remains readable", "deliverables": ["report"]},
        "authorization": {"mutations": ["append evidence files"], "session_ownership": "owned", "exit_permission": False},
        "status": "documented",
        "conclusion_level": "documented",
        "inputs": [{"role": "case", "path": "legacy.cas.h5", "sha256": "legacy-case-digest"}],
    })
    _write_json(run_dir / "gates.json", {
        "contract_revision": 3,
        "gates": [{
            "name": "delivery",
            "verdict": verdict,
            "reason": "legacy gate reported verbatim",
            "evidence": [],
            "evaluated_utc": created,
        }],
    })
    _write_json(run_dir / "outputs.json", {"outputs": [], "figures": []})
    (run_dir / "events.jsonl").write_text(
        json.dumps({"utc": created, "seq": 1, "phase": "frame", "action": "init_run", "status": "success"}) + "\n",
        encoding="utf-8",
    )
    return run_dir


def _data_rows(index_path: Path) -> list[str]:
    return [
        line for line in index_path.read_text(encoding="utf-8").splitlines()
        if line.startswith("| ") and "Run 文件夹" not in line and not line.startswith("| ---")
    ]


class HumanSummaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_new_layout_summary_uses_real_evidence_in_eight_sections(self) -> None:
        run_dir = _new_run(
            self.base,
            "case80-solve-1213-0520",
            mode="resume",
            created="2026-12-13T05:20:00Z",
        )
        store = RunArtifactStore(run_dir)
        case = self.base / "result.cas.h5"
        dat = self.base / "result.dat.h5"
        case.write_bytes(b"case-bytes")
        dat.write_bytes(b"data-bytes")
        promoted = store.promote_version("v2", case, dat)

        run = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
        baseline = run_dir / "inputs" / "baseline.txt"
        baseline.write_bytes(b"baseline-bytes")
        run["inputs"] = [{
            "role": "baseline",
            "path": baseline.relative_to(run_dir).as_posix(),
            "sha256": hashlib.sha256(b"baseline-bytes").hexdigest(),
        }]
        run.update({
            "migration_source": str(self.base / "legacy-source"),
            "migration_source_sha256": "legacy-source-digest",
            "migrated_utc": "2026-12-13T05:00:00Z",
        })
        store.write_json("run.json", run)
        store.write_json("gates.json", {
            "contract_revision": 4,
            "gates": [
                {
                    "name": "audit_convergence_conservation",
                    "verdict": "EVIDENCE-COMPLETE",
                    "reason": "measured residuals and flux closure recorded",
                    "evidence": [".evidence/v2/evidence/fluxes.json"],
                    "evaluated_utc": "2026-12-13T05:30:00Z",
                    "approver": None,
                    "signoff": None,
                },
                {
                    "name": "delivery",
                    "verdict": "UNKNOWN",
                    "reason": "named approver has not signed current evidence",
                    "evidence": [],
                    "evaluated_utc": "2026-12-13T05:30:00Z",
                    "approver": None,
                    "signoff": None,
                },
            ],
        })
        store.write_json("outputs.json", {
            "contract_revision": 4,
            "outputs": [{
                "path": "results/v2/tables/check.csv",
                "kind": "report",
                "inspected": False,
            }],
            "figures": [{
                "path": "results/v2/figures/field.png",
                "kind": "figure",
                "inspected": True,
            }],
        })
        store.append_jsonl("events.jsonl", {
            "utc": "2026-12-13T05:35:00Z",
            "seq": 2,
            "phase": "post",
            "action": "complete_post",
            "status": "success",
            "reason": "summary evidence staged",
        })
        store.write_json("current.json", {
            "schema": "run-layout/1",
            "result_version": "v2",
            "case_path": promoted["case_path"],
            "dat_path": promoted["dat_path"],
            "status": "pending-signoff",
            "updated_utc": "2026-12-13T05:35:00Z",
        })

        text = render_human_summary(run_dir)
        positions = [text.index(title) for title in SECTION_TITLES]
        self.assertEqual(positions, sorted(positions), text)

        self.assertIn("evidence summary for case80-solve-1213-0520", text)
        self.assertIn("`resume`", text)
        self.assertIn("legacy-source-digest", text)
        self.assertIn(hashlib.sha256(b"baseline-bytes").hexdigest(), text)
        self.assertIn("`v2`", text)
        self.assertIn(promoted["case_path"], text)
        self.assertIn(promoted["dat_path"], text)
        self.assertIn("EVIDENCE-COMPLETE", text)
        self.assertIn("UNKNOWN", text)
        self.assertIn("事件数: 2", text)
        self.assertIn("complete_post", text)
        self.assertIn("results/v2/tables/check.csv", text)
        self.assertIn("尚无具名签核记录", text)

        target = write_human_summary(run_dir)
        self.assertEqual(target, run_dir / "README.md")
        self.assertEqual(target.read_text(encoding="utf-8"), text)

    def test_legacy_run_is_readable_without_new_control_files(self) -> None:
        run_dir = _legacy_run(
            self.base,
            "legacy-post-1212-2300",
            created="2026-12-12T23:00:00Z",
            verdict="PASS",
        )
        text = render_human_summary(run_dir)
        for title in SECTION_TITLES:
            self.assertIn(title, text)
        self.assertIn("run 根目录（legacy）", text)
        self.assertIn("legacy evidence remains readable", text)
        self.assertIn("legacy-case-digest", text)
        self.assertIn("| delivery | PASS |", text)
        self.assertIn("`v1`", text)
        self.assertIn("事件数: 1", text)

        target = write_human_summary(run_dir)
        self.assertEqual(target, run_dir / "README.md")
        self.assertFalse((run_dir / ".evidence").exists())


class CanonicalClosureDisplayTest(unittest.TestCase):
    """Summary and index render the kernel's closure, not a local aggregation."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.run_dir = self.base / "case80-solve-1213-0520"
        init_run(self.run_dir, mode="resume", decision="canonical closure display")
        self.store = RunArtifactStore(self.run_dir)
        self.gates = json.loads(self.store.path_for("gates.json").read_text(encoding="utf-8"))
        for entry in self.gates["gates"]:
            entry["verdict"] = "N/A"
        self.delivery = next(entry for entry in self.gates["gates"] if entry["name"] == "delivery")
        self.delivery.update({"verdict": "PASS", "evidence": ["run.json"]})
        self.store.write_json("gates.json", self.gates)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _row(self) -> list[str]:
        index = rebuild_run_index(self.base)
        rows = [row for row in _data_rows(index) if self.run_dir.name in row]
        self.assertEqual(len(rows), 1, index.read_text(encoding="utf-8"))
        return [cell.strip() for cell in rows[0].split("|")[1:-1]]

    def test_closed_run_renders_pass_and_no_open_gates(self) -> None:
        text = render_human_summary(self.run_dir)
        self.assertIn("- Overall verdict: `PASS`", text)
        self.assertIn("- Open gates: 无", text)
        row = self._row()
        self.assertEqual(row[5], "PASS")
        self.assertIn("overall=PASS", row[6])
        self.assertIn("open=无", row[6])

    def test_fail_accepted_mutation_reopens_displayed_closure(self) -> None:
        self.delivery["verdict"] = "FAIL-ACCEPTED"
        self.store.write_json("gates.json", self.gates)

        text = render_human_summary(self.run_dir)
        self.assertIn("- Overall verdict: `UNCLOSED`", text)
        self.assertIn("delivery=FAIL-ACCEPTED", text)
        self.assertNotIn("- Overall verdict: `PASS`", text)
        row = self._row()
        self.assertEqual(row[5], "UNCLOSED")
        self.assertIn("open=delivery=FAIL-ACCEPTED", row[6])


class RunIndexTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.runs_dir = self.base / "projects" / "demo" / "runs"
        self.runs_dir.mkdir(parents=True)
        self.legacy = _legacy_run(
            self.runs_dir,
            "legacy-run-1212-2300",
            created="2026-12-12T23:00:00Z",
            verdict="EVIDENCE-COMPLETE",
        )
        self.first = _new_run(
            self.runs_dir,
            "case80-solve-1213-0520",
            mode="resume",
            created="2026-12-13T05:20:00Z",
        )
        self.second = _new_run(
            self.runs_dir,
            "case100-check-1213-0610",
            mode="post-only",
            created="2026-12-13T06:10:00Z",
        )
        for run_dir in (self.first, self.second):
            store = RunArtifactStore(run_dir)
            store.write_json("gates.json", {
                "contract_revision": 4,
                "gates": [{
                    "name": "delivery",
                    "verdict": "EVIDENCE-COMPLETE",
                    "reason": "measured evidence recorded",
                    "evidence": [],
                    "evaluated_utc": "2026-12-13T06:10:00Z",
                }],
            })

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rebuild_includes_all_runs_sorted_by_creation_without_renaming(self) -> None:
        index = rebuild_run_index(self.runs_dir)
        self.assertEqual(index, self.runs_dir / "INDEX.md")
        first_text = index.read_text(encoding="utf-8")
        self.assertIn("| Run 文件夹 | Case/Task | 创建 UTC | mode | status | overall verdict | 结果摘要 |", first_text)
        rows = _data_rows(index)
        self.assertEqual(len(rows), 3, first_text)
        folders = [row.split("|")[1].strip() for row in rows]
        self.assertEqual(folders, [self.legacy.name, self.first.name, self.second.name], first_text)

        for expected in (
            "case80 / solve",
            "case100 / check",
            "2026-12-13T05:20:00Z",
            "2026-12-13T06:10:00Z",
            "EVIDENCE-COMPLETE",
            "result=v1",
        ):
            self.assertIn(expected, first_text)

        self.assertTrue(self.legacy.is_dir())
        self.assertTrue(self.first.is_dir())
        self.assertTrue(self.second.is_dir())
        self.assertEqual(rebuild_run_index(self.runs_dir).read_text(encoding="utf-8"), first_text)

    def test_upsert_updates_one_row_without_duplicates_or_history_loss(self) -> None:
        rebuild_run_index(self.runs_dir)
        upsert_run_index(
            self.runs_dir,
            self.second,
            status="pending-signoff",
            summary="人工摘要=等待签核",
        )
        index = self.runs_dir / "INDEX.md"
        text = index.read_text(encoding="utf-8")
        rows = _data_rows(index)
        self.assertEqual(len(rows), 3, text)
        self.assertEqual(sum(row.count(self.second.name) for row in rows), 1, text)
        self.assertIn("pending-signoff", text)
        self.assertIn("人工摘要=等待签核", text)
        self.assertIn(self.legacy.name, text)
        self.assertIn(self.first.name, text)
        self.assertTrue(self.second.is_dir())

        upsert_run_index(self.runs_dir, self.second, status="pending-signoff", summary="人工摘要=等待签核")
        self.assertEqual(len(_data_rows(index)), 3, index.read_text(encoding="utf-8"))

    def test_upsert_reads_only_the_target_run(self) -> None:
        rebuild_run_index(self.runs_dir)
        seen: list[Path] = []
        real_store = human_summary.RunArtifactStore

        class RecordingStore(real_store):
            def __init__(self, run_dir: str | Path) -> None:
                super().__init__(run_dir)
                seen.append(Path(run_dir).resolve())

        with patch.object(human_summary, "RunArtifactStore", RecordingStore):
            upsert_run_index(self.runs_dir, self.second)
        self.assertEqual(set(seen), {self.second.resolve()})
        self.assertEqual(len(_data_rows(self.runs_dir / "INDEX.md")), 3)


class RefreshHumanViewsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.runs_dir = self.base / "projects" / "demo" / "runs"
        self.runs_dir.mkdir(parents=True)
        self.run_dir = _new_run(
            self.runs_dir,
            "case80-solve-1213-0520",
            mode="resume",
            created="2026-12-13T05:20:00Z",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_refresh_writes_both_views_and_reports_complete(self) -> None:
        result = refresh_human_views(self.run_dir, runs_dir=self.runs_dir)
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["errors"], [])
        readme = Path(result["readme"])
        index = Path(result["index"])
        self.assertEqual(readme, self.run_dir / "README.md")
        self.assertEqual(index, self.runs_dir / "INDEX.md")

        text = readme.read_text(encoding="utf-8")
        for title in SECTION_TITLES:
            self.assertIn(title, text)
        index_text = index.read_text(encoding="utf-8")
        self.assertIn("| Run 文件夹 | Case/Task | 创建 UTC | mode | status | overall verdict | 结果摘要 |", index_text)
        self.assertIn(self.run_dir.name, index_text)

    def test_refresh_reports_partial_when_one_write_fails(self) -> None:
        with patch("omp_platform.run_index.upsert_run_index", side_effect=OSError("index locked")):
            result = refresh_human_views(self.run_dir, runs_dir=self.runs_dir)
        self.assertEqual(result["status"], "partial", result)
        self.assertEqual(result["readme"], str(self.run_dir / "README.md"))
        self.assertIsNone(result["index"])
        self.assertEqual(result["errors"][0]["artifact"], "INDEX.md")

        with patch(
            "omp_platform.human_summary.write_human_summary", side_effect=OSError("readme locked")
        ):
            result = refresh_human_views(self.run_dir, runs_dir=self.runs_dir)
        self.assertEqual(result["status"], "partial", result)
        self.assertIsNone(result["readme"])
        self.assertEqual(result["index"], str(self.runs_dir / "INDEX.md"))
        self.assertEqual(result["errors"][0]["artifact"], "README.md")

    def test_manual_override_is_structured_and_survives_rebuild(self) -> None:
        rebuild_run_index(self.runs_dir)
        manual_summary = "第一行\n第二行 | 带竖线"
        upsert_run_index(
            self.runs_dir,
            self.run_dir,
            status="pending-signoff",
            summary=manual_summary,
        )
        sidecar = self.runs_dir / OVERRIDES_NAME
        self.assertTrue(sidecar.is_file())
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual(
            payload["runs"][self.run_dir.name],
            {"status": "pending-signoff", "summary": manual_summary},
        )
        index = self.runs_dir / "INDEX.md"
        self.assertIn("pending-signoff", index.read_text(encoding="utf-8"))
        self.assertIn("第一行<br>第二行 \\| 带竖线", index.read_text(encoding="utf-8"))

        rebuild_run_index(self.runs_dir)
        self.assertIn("pending-signoff", index.read_text(encoding="utf-8"))
        self.assertIn("第一行<br>第二行 \\| 带竖线", index.read_text(encoding="utf-8"))

        upsert_run_index(self.runs_dir, self.run_dir)
        self.assertIn("pending-signoff", index.read_text(encoding="utf-8"))
        self.assertIn("第一行<br>第二行 \\| 带竖线", index.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
