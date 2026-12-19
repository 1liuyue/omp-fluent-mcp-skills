"""Build a complete evidence report for one run directory in a single command.

Usage:
    python scripts/build_report.py <run-dir> [--report PATH] [--force-report]

Runs the full evidence pipeline:
  1. lint.py       — contract vocabulary consistency across references
  2. validate_run.py — structural closure and gate arithmetic
  3. run_summary.py  — unified verdict summary

Combines results into a single Markdown report. Read-only on the run
directory; writes only the named report file (refuses a path inside the run
directory, refuses overwrite without ``--force-report``).

Exit codes:
    0  report produced (verdict may still be FAIL or UNKNOWN)
    1  invocation or IO problem
    2  structural or evidence-contract failure
    3  handover not closed or inputs not rechecked
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(_SCRIPTS))
from evidence_checks import artifact_path
from review_archive import verify_reviews
def _run_script(name: str, *args: str) -> tuple[int, str, str]:
    cmd = [sys.executable, str(_SCRIPTS / name), *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return proc.returncode, proc.stdout, proc.stderr
def _is_within(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False
def build_report(run_dir: Path) -> tuple[int, str]:
    """Run the pipeline and return (exit_code, markdown_report)."""
    lines: list[str] = []
    lines.append(f"# Evidence report — {run_dir.name}")
    lines.append("")
    lines.append(f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}")
    lines.append("")

    overall_exit = 0

    # 1. lint
    lines.append("## Contract lint")
    lines.append("")
    if (_SCRIPTS / "lint.py").is_file():
        rc, out, err = _run_script("lint.py")
        if rc == 0:
            lines.append("✓ Vocabulary and contract consistency: clean")
        else:
            lines.append(f"✗ Lint failed (exit {rc})")
            if err.strip():
                lines.append("")
                lines.append("```")
                lines.append(err.strip()[:2000])
                lines.append("```")
            overall_exit = max(overall_exit, 2)
    else:
        lines.append("• Contract lint is not bundled with this package; run skill lint separately.")
    lines.append("")

    # 2. validate_run
    lines.append("## Structural validation")
    lines.append("")
    rc, out, err = _run_script("validate_run.py", str(run_dir))
    if rc == 0:
        lines.append("✓ Evidence closure: clean")
    elif rc in {3, 4}:
        lines.append("⚠ Contract revision is stale" if rc == 4 else "⚠ Handover not closed or inputs not rechecked")
        overall_exit = max(overall_exit, rc)
    else:
        lines.append(f"✗ Validation failed (exit {rc})")
        overall_exit = max(overall_exit, 2)
    if out.strip():
        try:
            data = json.loads(out)
            lines.append(f"Verdict: **{data.get('status', 'UNKNOWN')}**")
            findings = data.get("structural_problems", [])
            if findings:
                lines.append("")
                lines.append(f"Findings ({len(findings)}):")
                for f in findings[:20]:
                    lines.append(f"- `{f.get('code', '?')}` at `{f.get('location', '?')}`: {f.get('message', '')}")
        except ValueError:
            lines.append("")
            lines.append("```")
            lines.append(out.strip()[:2000])
            lines.append("```")
    lines.append("")

    # 3. run_summary
    lines.append("## Run summary")
    lines.append("")
    rc, out, err = _run_script("run_summary.py", str(run_dir), "--json")
    if rc == 0:
        try:
            summary = json.loads(out)
            lines.append(f"Run: **{summary.get('run_id', '?')}**  mode={summary.get('mode', '?')}  status={summary.get('status', '?')}")
            lines.append(f"Overall verdict: **{summary.get('overall_verdict', 'UNKNOWN')}**")
            gates = summary.get("gates", [])
            if gates:
                lines.append("")
                lines.append("| Gate | Verdict | Reason |")
                lines.append("|------|---------|--------|")
                for g in gates:
                    lines.append(f"| {g.get('name', '?')} | {g.get('verdict', '?')} | {g.get('reason', '')} |")
            counts = summary.get("gate_counts", {})
            if counts:
                parts = [f"{k}={v}" for k, v in sorted(counts.items())]
                lines.append("")
                lines.append(f"Gate counts: {', '.join(parts)}")
            uninsp = summary.get("uninspected_outputs", []) + summary.get("uninspected_figures", [])
            if uninsp:
                lines.append("")
                lines.append(f"⚠ Uninspected: {', '.join(uninsp)}")
        except ValueError:
            lines.append("```")
            lines.append(out.strip()[:2000])
            lines.append("```")
    else:
        lines.append(f"✗ Summary failed (exit {rc})")
        overall_exit = max(overall_exit, 2)
    lines.append("")

    # 4. optional multi-model review audit
    review_summary_path = artifact_path(run_dir, "reviews/review_summary.json")
    if review_summary_path.is_file():
        lines.append("## 多模型审查留痕")
        lines.append("")
        try:
            review = json.loads(review_summary_path.read_text(encoding="utf-8"))
            if "final_review_path" in review:
                current = verify_reviews(run_dir)
                fields = ("roster", "status", "final_review_path", "final_ai_verdict", "heterogeneous_final_review")
                if any(current[key] != review.get(key) for key in fields):
                    lines.append("交接记录与归档摘要不一致，须重新运行 review_archive summarize 后再引用终审结论。")
                    return max(overall_exit, 2), "\n".join(lines) + "\n"
            lines.append(
                f"- 交接链完整性: **{review.get('status', 'UNKNOWN')}**"
                f"（交接包=`{review.get('packet_count', 0)}`，分歧项=`{review.get('dissent_count', 0)}`）"
            )
            lines.append(
                f"- AI 终审建议结论: **{review.get('final_ai_verdict') or 'PENDING'}**"
                f"（异构独立终审=`{review.get('heterogeneous_final_review')}`）"
            )
            lines.append("- 决策留痕文档: `reviews/decision_audit_trail.md`")
            final_path = review.get("final_review_path", "reviews/99-final-review.md")
            if final_path and artifact_path(run_dir, final_path).is_file():
                lines.append(f"- 终审汇报文档: `{final_path}`")
            if review.get("status") != "PASS":
                overall_exit = max(overall_exit, 2)
        except (OSError, ValueError) as exc:
            lines.append(f"✗ 无法读取 review_summary.json: {exc}")
            overall_exit = max(overall_exit, 2)
        lines.append("")

    return overall_exit, "\n".join(lines) + "\n"
def main() -> int:
    parser = argparse.ArgumentParser(description="Build a complete evidence report for a run directory.")
    parser.add_argument("run_dir", type=Path, help="path to the run directory")
    parser.add_argument("--report", type=Path, help="write report to this file")
    parser.add_argument("--force-report", action="store_true", help="overwrite an existing report file")
    args = parser.parse_args()

    run_dir = args.run_dir.resolve()
    if not run_dir.is_dir():
        print(f"build_report.py: not a directory: {run_dir}", file=sys.stderr)
        return 1

    exit_code, report = build_report(run_dir)

    if args.report:
        report_path = args.report.resolve()
        if _is_within(report_path, run_dir):
            print("build_report.py: --report must not point inside the run directory", file=sys.stderr)
            return 1
        if report_path.exists() and not args.force_report:
            print(f"build_report.py: --report target exists; pass --force-report to overwrite: {report_path}", file=sys.stderr)
            return 1
        try:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(report, encoding="utf-8")
        except OSError as exc:
            print(f"build_report.py: cannot write report: {exc}", file=sys.stderr)
            return 1
        print(f"Report written: {report_path}")
    else:
        print(report)

    return exit_code
if __name__ == "__main__":
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
