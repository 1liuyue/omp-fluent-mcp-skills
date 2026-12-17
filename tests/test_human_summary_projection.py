"""Public-seam tests for the Human Summary kernel, Evidence Store facade and CLI."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
SUMMARY = SCRIPTS / "omp_platform" / "checks" / "run_summary.py"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.human_summary import (  # noqa: E402
    load_human_summary_facts,
    project_human_summary,
)
from omp_platform.checks import summary_projection  # noqa: E402


def _run_cli(run_dir: Path) -> dict:
    proc = subprocess.run(
        [sys.executable, str(SUMMARY), str(run_dir), "--json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


def _new_run(base: Path, name: str = "case80-solve-1213-0520") -> tuple[Path, RunArtifactStore]:
    run_dir = base / name
    init_run(run_dir, mode="audit", decision="human summary projection")
    return run_dir, RunArtifactStore(run_dir)


def _set_gates(store: RunArtifactStore, declared: list[str], entries: list[dict]) -> None:
    run = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    run["gates_declared"] = declared
    store.write_json("run.json", run)
    store.write_json("gates.json", {"contract_revision": run.get("contract_revision", 4), "gates": entries})


def _gate(name: str, verdict: object, reason: str = "") -> dict:
    return {"name": name, "verdict": verdict, "reason": reason or f"{name} reason", "evidence": []}


def _snapshot(root: Path) -> dict[str, tuple[int, int, str]]:
    return {
        path.relative_to(root).as_posix(): (
            path.stat().st_size,
            path.stat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in sorted(root.rglob("*")) if path.is_file()
    }


class DeclaredGateCompletenessTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir, self.store = _new_run(Path(self._tmp.name))

    def test_missing_declared_gate_cannot_pass(self) -> None:
        _set_gates(self.store, ["mesh", "delivery"], [_gate("mesh", "PASS")])
        projection = project_human_summary(self.run_dir)

        self.assertEqual(projection["declared_gates"], ["mesh", "delivery"])
        self.assertEqual(projection["reported_gates"], ["mesh"])
        self.assertEqual(projection["missing_gates"], ["delivery"])
        self.assertFalse(projection["closure"]["closed"])
        self.assertIn({"name": "delivery", "verdict": "MISSING"}, projection["closure"]["open_gates"])
        self.assertEqual(projection["overall_verdict"], "UNCLOSED")
        self.assertEqual(projection["evidence_status"], "incomplete")

        cli = _run_cli(self.run_dir)
        self.assertEqual(cli["overall_verdict"], "UNCLOSED")
        self.assertEqual(cli["missing_gates"], ["delivery"])
        self.assertEqual(cli["closure"], projection["closure"])

    def test_null_and_illegal_verdicts_are_unknown(self) -> None:
        _set_gates(self.store, ["mesh", "delivery"], [_gate("mesh", None), _gate("delivery", "banana")])
        projection = project_human_summary(self.run_dir)
        verdicts = {gate["name"]: gate["verdict"] for gate in projection["gates"]}

        self.assertEqual(verdicts, {"mesh": "UNKNOWN", "delivery": "UNKNOWN"})
        self.assertEqual(projection["gate_counts"], {"UNKNOWN": 2})
        self.assertNotIn("None", projection["gate_counts"])
        self.assertEqual(projection["overall_verdict"], "UNCLOSED")
        self.assertEqual(_run_cli(self.run_dir)["gate_counts"], {"UNKNOWN": 2})

    def test_unreadable_run_json_fails_closed(self) -> None:
        self.store.path_for("run.json").write_text("{broken", encoding="utf-8")
        self.store.write_json("gates.json", {
            "contract_revision": 4,
            "gates": [_gate("delivery", "PASS")],
        })
        projection = project_human_summary(self.run_dir)

        self.assertEqual(projection["overall_verdict"], "FAIL")
        self.assertEqual(projection["declaration"], "legacy")
        self.assertTrue(any("run.json" in item for item in projection["missing_evidence"]))
        self.assertEqual(_run_cli(self.run_dir)["overall_verdict"], "FAIL")


    def test_duplicate_and_undeclared_gates_are_first_class(self) -> None:
        _set_gates(
            self.store,
            ["mesh", "delivery"],
            [_gate("mesh", "PASS", "first"), _gate("mesh", "PASS", "second"), _gate("delivery", "PASS"), _gate("convergence", "PASS")],
        )
        projection = project_human_summary(self.run_dir)

        self.assertEqual(projection["duplicate_gates"], ["mesh"])
        self.assertEqual(projection["undeclared_gates"], ["convergence"])
        self.assertEqual(projection["reported_gates"], ["convergence", "delivery", "mesh"])
        self.assertEqual(projection["gate_counts"], {"PASS": 3})
        self.assertEqual({gate["name"]: gate["reason"] for gate in projection["gates"]}["mesh"], "second")
        self.assertEqual(projection["overall_verdict"], "PASS")
        self.assertEqual(projection["evidence_status"], "incomplete")


class EventAndCurrentFactsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir, self.store = _new_run(Path(self._tmp.name))
        _set_gates(self.store, ["delivery"], [_gate("delivery", "PASS")])

    def test_bad_jsonl_line_is_skipped_and_later_events_count(self) -> None:
        self.store.path_for("events.jsonl").write_text(
            "{broken\n"
            + json.dumps({"seq": 2, "phase": "frame", "status": "success", "action": "second"}) + "\n"
            + json.dumps({"seq": 3, "phase": "post", "status": "success", "action": "third"}) + "\n",
            encoding="utf-8",
        )
        projection = project_human_summary(self.run_dir)

        self.assertEqual(projection["event_count"], 2)
        self.assertEqual(projection["last_event"]["action"], "third")
        self.assertEqual([error["line"] for error in projection["event_parse_errors"]], [1])
        self.assertTrue(any("events.jsonl line 1 unreadable" in item for item in projection["missing_evidence"]))
        self.assertEqual(projection["evidence_status"], "incomplete")

        cli = _run_cli(self.run_dir)
        self.assertEqual(cli["event_count"], 2)
        self.assertEqual([error["line"] for error in cli["event_parse_errors"]], [1])
        self.assertEqual(cli["last_event"], projection["last_event"])

    def test_current_version_falls_back_through_manifest(self) -> None:
        self.store.write_json("current.json", {
            "schema": "run-layout/1",
            "result_version": "v3",
            "case_path": "case/run.cas.h5",
            "dat_path": "case/run.dat.h5",
            "status": "pending-signoff",
        })
        projection = project_human_summary(self.run_dir)
        self.assertEqual(projection["current"], {
            "result_version": "v3",
            "case_path": "case/run.cas.h5",
            "dat_path": "case/run.dat.h5",
            "status": "pending-signoff",
        })

        self.store.path_for("current.json").unlink()
        self.store.write_manifest({
            "schema": "run-layout/1",
            "current": {
                "result_version": "v2",
                "case_path": "case/manifest.cas.h5",
                "dat_path": "case/manifest.dat.h5",
                "status": "promoted",
            },
            "artifacts": {},
        })
        projection = project_human_summary(self.run_dir)
        self.assertEqual(projection["current"], {
            "result_version": "v2",
            "case_path": "case/manifest.cas.h5",
            "dat_path": "case/manifest.dat.h5",
            "status": "promoted",
        })
        self.assertEqual(_run_cli(self.run_dir)["current"], projection["current"])


class LegacyRunTest(unittest.TestCase):
    def test_legacy_defaults_v1_and_never_creates_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "legacy-post-1212-2300"
            run_dir.mkdir()
            (run_dir / "run.json").write_text(json.dumps({
                "schema_version": 3,
                "run_id": "legacy-post-1212-2300",
                "created_utc": "2026-12-12T23:00:00Z",
                "mode": "post-only",
                "objective": {"decision": "legacy remains readable", "deliverables": []},
                "status": "documented",
            }), encoding="utf-8")
            (run_dir / "gates.json").write_text(json.dumps({
                "contract_revision": 3,
                "gates": [_gate("delivery", "PASS", "legacy delivery")],
            }), encoding="utf-8")
            (run_dir / "outputs.json").write_text(json.dumps({"outputs": [], "figures": []}), encoding="utf-8")
            (run_dir / "events.jsonl").write_text(
                json.dumps({"utc": "2026-12-12T23:00:00Z", "seq": 1, "phase": "frame", "status": "success"}) + "\n",
                encoding="utf-8",
            )

            projection = project_human_summary(run_dir)
            self.assertEqual(projection["layout"], "legacy")
            self.assertEqual(projection["declaration"], "legacy")
            self.assertEqual(projection["declared_gates"], ["delivery"])
            self.assertEqual(projection["current"]["result_version"], "v1")
            self.assertEqual(projection["overall_verdict"], "PASS")
            self.assertFalse((run_dir / ".evidence").exists())
            self.assertEqual(_run_cli(run_dir)["current"]["result_version"], "v1")
            self.assertFalse((run_dir / ".evidence").exists())


class ReceiptAndReviewFactsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir, self.store = _new_run(Path(self._tmp.name))
        _set_gates(self.store, ["delivery"], [_gate("delivery", "PASS")])

    def test_review_receipt_state_is_projected(self) -> None:
        self.store.write_json("reviews/review_summary.json", {
            "status": "PASS",
            "chain_intact": True,
            "packet_count": 3,
            "dissent_count": 1,
            "final_ai_verdict": "proceed",
            "severity_counts": {"blocker": 1},
        })
        self.store.write_text_atomic("reviews/decision_audit_trail.md", "# trail\n")

        projection = project_human_summary(self.run_dir)
        self.assertEqual(projection["review"], {
            "status": "PASS",
            "available": True,
            "chain_intact": True,
            "packet_count": 3,
            "dissent_count": 1,
            "final_ai_verdict": "proceed",
            "severity_counts": {"blocker": 1},
            "has_audit_trail": True,
        })
        self.assertEqual(_run_cli(self.run_dir)["review"], projection["review"])

        self.store.path_for("reviews/review_summary.json").unlink()
        self.assertEqual(project_human_summary(self.run_dir)["review"]["status"], "missing")

    def test_l4a_and_error_receipt_facts(self) -> None:
        self.store.commit_artifact(
            "derived/l4a_yplus_audit.json",
            {
                "schema_version": "l4a-evidence-receipt/1",
                "status": "FAIL",
                "evidence_status": "FAIL",
                "confidence": {"level": "LOW", "limitations": ["y+ too low"]},
                "warnings": ["refine mesh"],
                "rollback": {"target": "L0", "reason": "refine near-wall mesh"},
                "locator": "derived/l4a_yplus_audit.json",
            },
            canonical_id="l4a_yplus_audit",
            kind="report",
            step="validate_results",
            producer="test",
        )
        self.store.write_json("derived/l4a_time_step.json", {
            "schema_version": "l4a-evidence-receipt/1",
            "status": "PASS",
            "evidence_status": "PASS",
            "locator": "derived/l4a_time_step.json",
        })
        self.store.commit_receipt(
            {
                "status": "error",
                "error_code": "invalid_arguments",
                "error_class": "validation",
                "tool": "run_code",
                "route": "solve",
                "message": "bad arguments",
                "recovery": {"kind": "fix_arguments"},
            },
            tool="run_code",
            producer="run_code",
            step="error",
        )
        self.store.commit_receipt(
            {
                "status": "ok",
                "kind": "approved_transaction",
                "outcome": "success",
                "tool": "approved_transaction",
            },
            tool="approved_transaction",
            producer="approved_transaction",
            step="validate_setup",
        )

        projection = project_human_summary(self.run_dir)
        self.assertEqual(len(projection["l4a"]), 1)
        l4a = projection["l4a"][0]
        self.assertEqual(l4a["status"], "FAIL")
        self.assertEqual(l4a["confidence_level"], "LOW")
        self.assertTrue(l4a["rollback_required"])
        self.assertEqual(l4a["rollback_target"], "L0")
        self.assertEqual(l4a["unverified"], ["y+ too low", "refine mesh"])

        self.assertEqual([item["locator"] for item in projection["l4a"]], ["derived/l4a_yplus_audit.json"])
        facts = load_human_summary_facts(self.run_dir)
        facts["l4a_receipts"]["l4a_time_step.json"] = {"status": "PASS", "locator": "derived/l4a_time_step.json"}
        self.assertEqual(
            [item["locator"] for item in summary_projection.project(facts)["l4a"]],
            ["derived/l4a_yplus_audit.json"],
        )

        receipts = projection["error_receipts"]
        self.assertEqual(receipts["count"], 1)
        self.assertEqual(receipts["latest"]["status"], "error")
        self.assertEqual(receipts["latest"]["step"], "error")
        self.assertEqual(receipts["latest"]["error_class"], "validation")
        self.assertEqual(receipts["latest"]["recovery"], "fix_arguments")

        cli = _run_cli(self.run_dir)
        self.assertEqual(cli["l4a"], projection["l4a"])
        self.assertEqual(cli["error_receipts"], projection["error_receipts"])

    def test_outputs_and_figures_stay_summary_tier(self) -> None:
        self.store.write_json("outputs.json", {
            "outputs": [{"path": "results/v1/tables/a.csv", "kind": "report", "inspected": False}],
            "figures": [
                {"path": "results/v1/figures/a.png", "kind": "figure", "inspected": True},
                {"path": "results/v1/figures/b.png", "kind": "figure", "inspected": False},
            ],
        })
        projection = project_human_summary(self.run_dir)
        self.assertEqual(projection["output_count"], 1)
        self.assertEqual(projection["figure_count"], 2)
        self.assertEqual(projection["uninspected_outputs"], ["results/v1/tables/a.csv"])
        self.assertEqual(projection["uninspected_figures"], ["results/v1/figures/b.png"])
        self.assertNotIn("events", projection)
        self.assertNotIn("figure_metadata", projection)


class ProjectionParityAndReadOnlyTest(unittest.TestCase):
    def test_kernel_facade_and_cli_share_one_projection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, store = _new_run(Path(directory))
            _set_gates(
                store,
                ["mesh", "delivery", "reference_consistency"],
                [_gate("mesh", None), _gate("mesh", "PASS"), _gate("delivery", "PASS"), _gate("convergence", "PASS")],
            )
            store.path_for("events.jsonl").write_text(
                "{broken\n" + json.dumps({"seq": 2, "phase": "post", "status": "success", "action": "second"}) + "\n",
                encoding="utf-8",
            )
            store.write_json("current.json", {"result_version": "v2", "status": "pending-signoff"})
            store.write_json("reviews/review_summary.json", {"status": "PASS", "chain_intact": True, "packet_count": 2, "dissent_count": 0})
            store.write_json("outputs.json", {"outputs": [], "figures": []})

            kernel = summary_projection.project(load_human_summary_facts(run_dir))
            facade = project_human_summary(run_dir)
            cli = _run_cli(run_dir)
            self.assertEqual(kernel, facade)
            for key in (
                "schema", "overall_verdict", "declared_gates", "reported_gates", "missing_gates",
                "duplicate_gates", "undeclared_gates", "evidence_status", "missing_evidence",
                "event_count", "last_event", "event_parse_errors", "current", "closure",
                "gate_counts", "review", "l4a", "error_receipts", "output_count",
                "figure_count", "uninspected_outputs", "uninspected_figures",
            ):
                self.assertEqual(cli[key], facade[key], key)
            self.assertEqual(facade["missing_gates"], ["reference_consistency"])
            self.assertEqual(facade["duplicate_gates"], ["mesh"])
            self.assertEqual(facade["undeclared_gates"], ["convergence"])
            self.assertEqual(facade["overall_verdict"], "UNCLOSED")

    def test_projection_and_cli_leave_the_run_tree_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir, store = _new_run(Path(directory))
            _set_gates(store, ["delivery"], [_gate("delivery", "PASS")])
            before = _snapshot(run_dir)

            project_human_summary(run_dir)
            summary_projection.project(load_human_summary_facts(run_dir))
            _run_cli(run_dir)

            self.assertEqual(_snapshot(run_dir), before)


if __name__ == "__main__":
    unittest.main()
