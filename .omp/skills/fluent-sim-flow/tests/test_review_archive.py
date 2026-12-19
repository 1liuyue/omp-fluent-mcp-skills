from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[4] / "packages" / "omp-fluent-mcp" / "src"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks import build_report  # noqa: E402
from omp_platform.checks.review_archive import main as archive_main, sha256_file, verify_reviews  # noqa: E402


def _write_packet(
    run_dir: Path,
    filename: str,
    *,
    handoff_id: str,
    stage: str,
    round_num: int,
    created_utc: str,
    agent: str,
    model_id: str,
    verdict: str,
    review_kind: str | None = None,
    upstream_rel: str | None = None,
    evidence_refs: list[str] | None = None,
    findings: list[dict] | None = None,
    decisions: list[dict] | None = None,
) -> Path:
    reviews = run_dir / "reviews"
    reviews.mkdir(parents=True, exist_ok=True)
    upstream = None
    if upstream_rel is not None:
        upstream = {"path": upstream_rel, "sha256": sha256_file(run_dir / upstream_rel)}
    payload = {
        "schema_version": 1,
        "handoff_id": handoff_id,
        "run_id": run_dir.name,
        "stage": stage,
        "round": round_num,
        "created_utc": created_utc,
        "actor": {"agent": agent, "model_id": model_id, "fresh_context": True},
        "upstream_handoff": upstream,
        "evidence_refs": evidence_refs or [],
        "verdict": verdict,
        "findings": findings or [],
        "decisions": decisions or [],
        "next_stage_contract": {"target_agent": "next", "allowed_actions": [], "must_verify": []},
    }
    if review_kind is not None:
        payload["review_kind"] = review_kind
    json_path = reviews / filename
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    json_path.with_suffix(".md").write_text(f"# Handoff {handoff_id}\n\nVerified.\n", encoding="utf-8")
    return json_path


class ThreeRoleReviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / ".evidence"
        self.store.mkdir()
        self.last = None
        self.number = 0

    def packet(self, stage, name, verdict="proceed", *, kind=None, model=None, minute=None):
        self.number += 1
        model = model or ("review-b" if stage == "reviewer" else "solver-a")
        stamp = minute if minute is not None else self.number
        path = _write_packet(
            self.store, name + ".json", handoff_id=name, stage=stage, round_num=self.number,
            created_utc=f"2026-11-20T10:{stamp:02}:00Z", agent="cfd-" + stage,
            model_id=model, verdict=verdict, review_kind=kind, upstream_rel=self.last,
        )
        self.last = "reviews/" + path.name
        return path

    def test_recovery_and_pre_review_order_follows_upstream_not_filename(self):
        self.packet("planner", "02-proposal-r1-handoff")
        self.packet("reviewer", "01-plan-review-r1", kind="plan")
        self.packet("runner", "03-execution-r1-handoff", "revise")
        self.packet("reviewer", "04-correction-r1-handoff", "revise", kind="diagnosis")
        self.packet("planner", "02-proposal-r2-handoff")
        self.packet("reviewer", "01-plan-review-r2", kind="plan")
        self.packet("runner", "03-execution-r2-handoff")
        self.packet("reviewer", "99-final-review-r2", "recommend-evidence-complete", kind="final")
        result = verify_reviews(self.root)
        self.assertEqual(result["problems"], [])
        self.assertEqual([row["round"] for row in result["roster"]], list(range(1, 9)))
        self.assertTrue(result["heterogeneous_final_review"])
        self.assertEqual(result["final_review_path"], ".evidence/reviews/99-final-review-r2.md")

    @patch.object(build_report, "_run_script", return_value=(0, "{}", ""))
    def test_report_only_links_current_final(self, _run_script):
        self.packet("planner", "plan")
        self.packet("runner", "execute")
        self.packet("reviewer", "99-final-review-r1", "recommend-evidence-complete", kind="final")
        summary = verify_reviews(self.root)
        (self.store / "reviews" / "review_summary.json").write_text(json.dumps(summary), encoding="utf-8")
        code, report = build_report.build_report(self.root)
        self.assertEqual(code, 0)
        self.assertIn("99-final-review-r1.md", report)
        self.packet("planner", "revised")
        code, report = build_report.build_report(self.root)
        self.assertEqual(code, 2)
        self.assertIn("review_archive summarize", report)
        self.assertNotIn("recommend-evidence-complete", report)

    def test_intermediate_reviews_and_superseded_final_do_not_close_run(self):
        self.packet("planner", "plan")
        self.packet("reviewer", "pre", kind="plan")
        self.assertFalse(verify_reviews(self.root)["has_final_review"])
        self.packet("runner", "execute")
        self.packet("reviewer", "audit", "revise", kind="final")
        self.assertEqual(verify_reviews(self.root)["final_ai_verdict"], "revise")
        self.packet("planner", "changed-plan")
        result = verify_reviews(self.root)
        self.assertEqual(result["status"], "PASS")
        self.assertFalse(result["has_final_review"])
        self.assertIsNone(result["final_ai_verdict"])
        self.packet("runner", "retry", "revise")
        self.packet("reviewer", "diagnosis", "revise", kind="diagnosis")
        self.assertFalse(verify_reviews(self.root)["has_final_review"])

    def test_model_fallback_context_size_and_aliases_do_not_prove_independence(self):
        self.packet("planner", "plan", model="magpie/auto/step-5:high")
        self.packet("runner", "execute", model="third-model")
        for i, model in enumerate(("step-5@256k", "third-model", "UNKNOWN", "@cfd_review")):
            self.packet("reviewer", f"audit-{i}", "recommend-evidence-complete", kind="final", model=model)
            result = verify_reviews(self.root)
            self.assertEqual(result["status"], "PASS")
            self.assertFalse(result["heterogeneous_final_review"])

    def test_standalone_audit_cannot_claim_cross_model_independence(self):
        self.packet("reviewer", "audit", "recommend-evidence-complete", kind="final")
        self.assertFalse(verify_reviews(self.root)["heterogeneous_final_review"])

    def test_invalid_review_or_backdated_packet_is_blocked(self):
        self.packet("planner", "plan", minute=7)
        self.packet("reviewer", "pre", "recommend-evidence-complete", kind="plan", minute=6)
        self.packet("reviewer", "missing-kind", minute=8)
        result = verify_reviews(self.root)
        self.assertEqual({p["code"] for p in result["problems"]},
                         {"timestamp_regressed", "premature_recommendation", "invalid_review_kind"})
        self.assertFalse(result["chain_intact"])

    def test_fork_cannot_supply_a_final_review(self):
        self.packet("planner", "plan")
        parent = self.last
        self.packet("runner", "execute")
        self.last = parent
        self.packet("reviewer", "audit", "recommend-evidence-complete", kind="final")
        result = verify_reviews(self.root)
        self.assertIn("forked_chain", {p["code"] for p in result["problems"]})
        self.assertFalse(result["has_final_review"])


class ReviewArchiveTest(unittest.TestCase):
    def _build_valid_chain(self, run_dir: Path) -> None:
        (run_dir / "derived").mkdir(parents=True, exist_ok=True)
        (run_dir / "derived" / "baseline.json").write_text('{"ok": true}\n', encoding="utf-8")
        (run_dir / "derived" / "transcript_diagnosis.json").write_text('{"stall_detected": true}\n', encoding="utf-8")
        (run_dir / "gates.json").write_text('{"gates": {}}\n', encoding="utf-8")

        _write_packet(
            run_dir,
            "01-precheck-handoff.json",
            handoff_id="01-precheck",
            stage="pre-checker",
            round_num=1,
            created_utc="2026-11-20T10:00:00Z",
            agent="cfd-pre-checker",
            model_id="model-a-plan",
            verdict="proceed",
            evidence_refs=["derived/baseline.json"],
        )
        _write_packet(
            run_dir,
            "02-proposal-handoff.json",
            handoff_id="02-proposal",
            stage="generator",
            round_num=1,
            created_utc="2026-11-20T10:05:00Z",
            agent="cfd-generator",
            model_id="model-b-code",
            verdict="proceed",
            upstream_rel="reviews/01-precheck-handoff.json",
            evidence_refs=["derived/baseline.json"],
            decisions=[
                {
                    "id": "D-01",
                    "topic": "Initial momentum scheme",
                    "proposal": "second-order upwind",
                    "status": "proposed",
                    "rationale": "standard steady baseline",
                }
            ],
        )
        _write_packet(
            run_dir,
            "03-execution-r1-handoff.json",
            handoff_id="03-execution-r1",
            stage="runner",
            round_num=1,
            created_utc="2026-11-20T10:20:00Z",
            agent="cfd-runner",
            model_id="model-c-exec",
            verdict="revise",
            upstream_rel="reviews/02-proposal-handoff.json",
            evidence_refs=["derived/transcript_diagnosis.json"],
            findings=[
                {
                    "id": "F-01",
                    "severity": "major",
                    "claim": "Continuity residual stalled at 2e-2",
                    "evidence_path": "derived/transcript_diagnosis.json",
                    "action_required": "Hand off to corrector",
                }
            ],
        )
        _write_packet(
            run_dir,
            "04-correction-r1-handoff.json",
            handoff_id="04-correction-r1",
            stage="corrector",
            round_num=1,
            created_utc="2026-11-20T10:25:00Z",
            agent="cfd-corrector",
            model_id="model-a-plan",
            verdict="proceed",
            upstream_rel="reviews/03-execution-r1-handoff.json",
            evidence_refs=["derived/transcript_diagnosis.json"],
            decisions=[
                {
                    "id": "D-02",
                    "topic": "Single-variable URF adjustment",
                    "proposal": "pressure URF 0.3 -> 0.2 from checkpoint",
                    "status": "revised",
                    "rationale": "mitigate continuity oscillation",
                }
            ],
        )
        _write_packet(
            run_dir,
            "05-execution-r2-handoff.json",
            handoff_id="05-execution-r2",
            stage="runner",
            round_num=2,
            created_utc="2026-11-20T10:40:00Z",
            agent="cfd-runner",
            model_id="model-c-exec",
            verdict="proceed",
            upstream_rel="reviews/04-correction-r1-handoff.json",
            evidence_refs=["gates.json"],
        )
        _write_packet(
            run_dir,
            "99-final-review.json",
            handoff_id="99-final-review",
            stage="final-reviewer",
            round_num=1,
            created_utc="2026-11-20T10:50:00Z",
            agent="cfd-final-reviewer",
            model_id="model-d-audit",
            verdict="recommend-evidence-complete",
            upstream_rel="reviews/05-execution-r2-handoff.json",
            evidence_refs=["gates.json"],
        )

    def test_valid_six_step_chain_summarizes_and_generates_audit_trail(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "demo-run"
            run_dir.mkdir()
            self._build_valid_chain(run_dir)
            rc = archive_main(["summarize", str(run_dir)])
            self.assertEqual(rc, 0)

            summary = json.loads((run_dir / "reviews" / "review_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "PASS")
            self.assertEqual(summary["packet_count"], 6)
            self.assertTrue(summary["heterogeneous_final_review"])
            self.assertEqual(summary["final_ai_verdict"], "recommend-evidence-complete")
            self.assertEqual(summary["dissent_count"], 1)

            trail = (run_dir / "reviews" / "decision_audit_trail.md").read_text(encoding="utf-8")
            self.assertIn("model-d-audit", trail)
            self.assertIn("D-02", trail)
            self.assertIn("多模型仿真审查与决策留痕报告", trail)
            self.assertIn("人工审批人", trail)

    def test_tampering_upstream_handoff_breaks_sha256_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "tamper-run"
            run_dir.mkdir()
            self._build_valid_chain(run_dir)
            # Tamper with an intermediate packet after downstream recorded its hash
            p = run_dir / "reviews" / "02-proposal-handoff.json"
            p.write_text(p.read_text(encoding="utf-8") + "\n ", encoding="utf-8")

            summary = verify_reviews(run_dir)
            self.assertEqual(summary["status"], "FAIL")
            codes = {prob["code"] for prob in summary["problems"]}
            self.assertIn("upstream_hash_mismatch", codes)

    def test_ai_attempting_human_pass_verdict_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "overclaim-run"
            run_dir.mkdir()
            (run_dir / "gates.json").write_text("{}\n", encoding="utf-8")
            _write_packet(
                run_dir,
                "99-final-review.json",
                handoff_id="99-final-review",
                stage="final-reviewer",
                round_num=1,
                created_utc="2026-11-20T10:50:00Z",
                agent="cfd-final-reviewer",
                model_id="model-d-audit",
                verdict="PASS",
                evidence_refs=["gates.json"],
            )
            summary = verify_reviews(run_dir)
            self.assertEqual(summary["status"], "FAIL")
            codes = {prob["code"] for prob in summary["problems"]}
            self.assertIn("invalid_verdict", codes)

    def test_finding_missing_required_fields_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "bad-finding-run"
            run_dir.mkdir()
            (run_dir / "gates.json").write_text("{}\n", encoding="utf-8")
            _write_packet(
                run_dir,
                "02-proposal-handoff.json",
                handoff_id="02-proposal",
                stage="generator",
                round_num=1,
                created_utc="2026-11-20T10:05:00Z",
                agent="cfd-generator",
                model_id="model-b-code",
                verdict="proceed",
                evidence_refs=["gates.json"],
                findings=[{"id": "F-1", "severity": "info", "text": "free text only"}],
            )
            summary = verify_reviews(run_dir)
            self.assertEqual(summary["status"], "FAIL")
            codes = {prob["code"] for prob in summary["problems"]}
            self.assertIn("invalid_finding", codes)

    def test_decision_missing_required_fields_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "bad-decision-run"
            run_dir.mkdir()
            (run_dir / "gates.json").write_text("{}\n", encoding="utf-8")
            _write_packet(
                run_dir,
                "02-proposal-handoff.json",
                handoff_id="02-proposal",
                stage="generator",
                round_num=1,
                created_utc="2026-11-20T10:05:00Z",
                agent="cfd-generator",
                model_id="model-b-code",
                verdict="proceed",
                evidence_refs=["gates.json"],
                decisions=[{"id": "D-1", "status": "approved", "text": "free text only"}],
            )
            summary = verify_reviews(run_dir)
            self.assertEqual(summary["status"], "FAIL")
            codes = {prob["code"] for prob in summary["problems"]}
            self.assertIn("invalid_decision", codes)


if __name__ == "__main__":
    unittest.main()
