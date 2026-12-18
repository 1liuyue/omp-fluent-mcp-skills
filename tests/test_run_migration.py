"""Legacy run migration and historical compatibility tests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "scripts", ROOT / "packages" / "omp-fluent-mcp" / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.gate_table import CONTRACT_REVISION, STEPS_PATH, default_contract  # noqa: E402
from omp_platform.checks.init_run import init_run  # noqa: E402
from migrate_run import migrate_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.checks.validate_run import Validator  # noqa: E402


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _validate_exit(run_dir: Path) -> int:
    return Validator(run_dir, default_contract()).run_all(True)["exit_code"]


class RunMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_legacy(self, *, mode: str = "post-only", name: str = "legacy-run") -> Path:
        source = self.base / name
        source.mkdir(parents=True)
        input_file = self.base / f"{name}.STEP"
        input_file.write_bytes(b"legacy geometry")
        probe = self.base / f"{name}-probe.json"
        _write_json(probe, {"tool_names": ["inspect_saved_case", "validate_run"]})
        init_run(
            source,
            mode=mode,
            decision=f"legacy {mode} migration fixture",
            inputs=[f"geometry={input_file}"],
            adapter_probe=probe,
            with_reviews=True,
        )
        evidence = source / ".evidence"
        for filename in ("run.json", "gates.json", "outputs.json", "events.jsonl"):
            shutil.move(str(evidence / filename), str(source / filename))
        shutil.move(str(evidence / "v1" / "evidence"), str(source / "derived"))
        shutil.move(str(evidence / "v1" / "receipts"), str(source / "raw"))
        shutil.move(str(source / "results" / "v1" / "figures"), str(source / "figures"))
        shutil.move(str(evidence / "v1" / "qa"), str(source / "qa"))
        shutil.move(str(evidence / "reviews"), str(source / "reviews"))
        shutil.rmtree(evidence)
        shutil.rmtree(source / "results")

        _write_json(source / "derived" / "baseline.json", {"zones": {}, "legacy": True})
        (source / "figures" / "legacy.png").write_bytes(b"legacy-figure")
        _write_json(source / "qa" / "acceptance.json", {"figures": {}})
        _write_json(source / "reviews" / "legacy-handoff.json", {"decisions": []})
        (source / "legacy-transcript.trn").write_text("iter continuity\n1 1e-3\n", encoding="utf-8")

        run = json.loads((source / "run.json").read_text(encoding="utf-8"))
        run["contract_revision"] = 3
        run.pop("steps", None)
        run.pop("steps_sha256", None)
        _write_json(source / "run.json", run)
        gates = json.loads((source / "gates.json").read_text(encoding="utf-8"))
        gates["contract_revision"] = 3
        gates["gates"][0].update(
            {
                "verdict": "PASS",
                "approver": "legacy-operator",
                "approval_method": "operator-review",
                "signoff": {"subject": "legacy-signoff"},
                "evidence": ["derived/baseline.json"],
            }
        )
        _write_json(source / "gates.json", gates)
        outputs = json.loads((source / "outputs.json").read_text(encoding="utf-8"))
        outputs["contract_revision"] = 3
        outputs["outputs"] = [
            {
                "path": "derived/baseline.json",
                "producer": "legacy",
                "sources": ["run.json"],
                "kind": "report",
                "metric_ids": [],
                "units": "",
                "inspected": True,
                "inspection": {"method": "operator-review", "by": "legacy-operator"},
            }
        ]
        _write_json(source / "outputs.json", outputs)
        return source

    def test_migration_creates_new_layout_and_resets_signoff(self):
        source = self.make_legacy()
        case = self.base / "current.cas.h5"
        dat = self.base / "current.dat.h5"
        case.write_bytes(b"case")
        dat.write_bytes(b"data")
        before = _tree_hashes(source)
        self.assertEqual(_validate_exit(source), 4)

        destination = self.base / "case80-check-1213-0520"
        result = migrate_run(source, destination, case=str(case), dat=str(dat))
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["contract_revision"], CONTRACT_REVISION)
        self.assertEqual(result["validation"]["structural_problem_count"], 0)
        self.assertEqual(result["validation"]["exit_code"], 3)
        self.assertEqual(_tree_hashes(source), before)
        self.assertEqual(_validate_exit(source), 4)

        store = RunArtifactStore(destination)
        run = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
        self.assertEqual(run["contract_revision"], 4)
        self.assertEqual(len(run["steps"]), 10)
        self.assertEqual(run["steps_sha256"], hashlib.sha256(STEPS_PATH.read_bytes()).hexdigest())
        self.assertNotIn("grant", run["authorization"])
        self.assertEqual(run["status"], "framed")
        self.assertEqual(run["conclusion_level"], "unverified")
        self.assertTrue(all(item["path"].startswith(str(destination / "inputs")) for item in run["inputs"]))

        gates = json.loads(store.path_for("gates.json").read_text(encoding="utf-8"))["gates"]
        self.assertTrue(all(item["signoff"] is None for item in gates))
        self.assertTrue(all(item["verdict"] in {"UNKNOWN", "N/A"} for item in gates))
        outputs = json.loads(store.path_for("outputs.json").read_text(encoding="utf-8"))
        self.assertTrue(all(item["inspected"] is False for item in outputs["outputs"]))

        self.assertEqual((destination / "case" / case.name).read_bytes(), b"case")
        self.assertEqual((destination / "case" / dat.name).read_bytes(), b"data")
        self.assertTrue((destination / ".evidence" / "v1" / "evidence" / "baseline.json").is_file())
        self.assertTrue((destination / ".evidence" / "v1" / "receipts" / "probe-adapter.json").is_file())
        self.assertTrue((destination / "results" / "v1" / "figures" / "legacy.png").is_file())
        self.assertTrue((destination / ".evidence" / "v1" / "qa" / "acceptance.json").is_file())
        self.assertTrue((destination / ".evidence" / "reviews" / "legacy-handoff.json").is_file())
        self.assertTrue((destination / ".evidence" / "v1" / "receipts" / "migration.json").is_file())
        self.assertTrue((destination / "README.md").is_file())
        migration = json.loads((destination / ".evidence" / "v1" / "receipts" / "migration.json").read_text(encoding="utf-8"))
        self.assertEqual(migration["source_run_sha256"], before["run.json"])
        self.assertTrue(migration["signoff_reset"])
        manifest = json.loads(store.path_for("manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["current"]["result_version"], "v1")
        self.assertIn("README.md", manifest["artifacts"])
        self.assertIn(".evidence/run.json", manifest["artifacts"])
        self.assertEqual(
            manifest["artifacts"][".evidence/run.json"]["sha256"],
            hashlib.sha256(store.path_for("run.json").read_bytes()).hexdigest(),
        )
        events = [json.loads(line) for line in store.path_for("events.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events[-1]["action"], "migrate_run")

    def test_destination_and_current_revision_are_refused(self):
        source = self.make_legacy()
        destination = self.base / "case80-check-1213-0520"
        destination.mkdir()
        with self.assertRaises(FileExistsError):
            migrate_run(source, destination)
        current = self.base / "current-run"
        init_run(current, mode="post-only", decision="already current")
        with self.assertRaises(ValueError):
            migrate_run(current, self.base / "unused")

    def test_solve_mode_requires_explicit_case_data_pair(self):
        source = self.make_legacy(mode="fresh-solve", name="legacy-solve")
        destination = self.base / "case80-solve-1213-0520"
        with self.assertRaises(ValueError):
            migrate_run(source, destination)
        self.assertFalse(destination.exists())

    def test_missing_input_and_child_runs_are_refused_before_writing(self):
        source = self.make_legacy()
        run_path = source / "run.json"
        run = json.loads(run_path.read_text(encoding="utf-8"))
        input_path = Path(run["inputs"][0]["path"])
        input_path.unlink()
        with self.assertRaises(FileNotFoundError):
            migrate_run(source, self.base / "missing-input-dest")
        self.assertFalse((self.base / "missing-input-dest").exists())

        input_path.write_bytes(b"legacy geometry")
        run["child_runs"] = [{"run_id": "child", "mode": "post-only"}]
        _write_json(run_path, run)
        with self.assertRaises(ValueError):
            migrate_run(source, self.base / "child-dest")
        self.assertFalse((self.base / "child-dest").exists())

    def test_cli_reports_success_json(self):
        source = self.make_legacy()
        destination = self.base / "case80-check-1213-0520"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "migrate_run.py"), str(source), "--dest", str(destination)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["validation"]["structural_problem_count"], 0)


if __name__ == "__main__":
    unittest.main()
