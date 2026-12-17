from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[4] / "packages" / "omp-fluent-mcp" / "src"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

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
    json_path = reviews / filename
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    json_path.with_suffix(".md").write_text(f"# Handoff {handoff_id}\n\nVerified.\n", encoding="utf-8")
    return json_path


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
