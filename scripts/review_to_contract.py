"""Left-shift flywheel: scan review handoff packets and propose contract/validator rules."""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MCP_COMPAT_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(MCP_COMPAT_SRC) not in sys.path:
    sys.path.insert(0, str(MCP_COMPAT_SRC))

from pyfluent_mcp_compat.contracts import contract_rule_catalog  # noqa: E402

SEVERITY_WEIGHT = {"blocker": 3, "major": 2, "minor": 1, "info": 0}


def _match_contract_rules(text: str, catalog: list[dict[str, Any]]) -> list[str]:
    low = text.lower()
    matched: list[str] = []
    for entry in catalog:
        if any(kw in low for kw in entry["keywords"]):
            matched.append(str(entry["rule_id"]))
    return matched


def _suggest_target(text: str) -> str:
    low = text.lower()
    if any(tok in low for tok in ("pyfluent", "run_code", "import", "settings.", "arguments", "workflow", "task.", "solver.", "meshing.")):
        return "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/contracts.py"
    if any(tok in low for tok in ("residual", "urf", "divergence", "checkpoint", "continuity", "dt ", "relax")):
        return "packages/omp-fluent-mcp/src/omp_platform/recovery_state_machine.py"
    return "packages/omp-fluent-mcp/src/omp_platform/checks/validate_run.py"


def _normalize_topic(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text.lower()).strip()
    return cleaned[:96] or "unspecified"


def _discover_review_dirs(projects_root: Path, run_dir: Path | None) -> list[Path]:
    if run_dir is not None:
        rev = Path(run_dir).resolve() / "reviews"
        return [rev] if rev.is_dir() else []
    if not projects_root.is_dir():
        return []
    return sorted(p for p in projects_root.glob("*/runs/*/reviews") if p.is_dir())


def analyze_reviews(
    *,
    projects_root: Path = ROOT / "projects",
    run_dir: Path | None = None,
) -> dict[str, Any]:
    """Scan review handoff JSON packets and rank uncovered findings for left-shifting."""
    catalog = contract_rule_catalog()
    review_dirs = _discover_review_dirs(projects_root, run_dir)
    covered_counts: dict[str, int] = defaultdict(int)
    grouped_uncovered: dict[tuple[str, str], dict[str, Any]] = {}
    packets_scanned = 0
    findings_scanned = 0

    for rev_dir in review_dirs:
        run_label = rev_dir.parent.name
        for pkt_path in sorted(rev_dir.glob("*.json")):
            if pkt_path.name == "review_summary.json":
                continue
            try:
                pkt = json.loads(pkt_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(pkt, dict):
                continue
            packets_scanned += 1
            for finding in pkt.get("findings") or []:
                if not isinstance(finding, dict):
                    continue
                findings_scanned += 1
                severity = str(finding.get("severity") or "minor").lower()
                claim = str(finding.get("claim") or "")
                action = str(finding.get("action_required") or "")
                combined = f"{claim}\n{action}".strip()
                matched_rules = _match_contract_rules(combined, catalog)
                if matched_rules:
                    for rid in matched_rules:
                        covered_counts[rid] += 1
                    continue
                if severity not in {"blocker", "major"}:
                    continue
                target = _suggest_target(combined)
                key = (_normalize_topic(claim), target)
                bucket = grouped_uncovered.setdefault(
                    key,
                    {
                        "topic": claim or key[0],
                        "suggested_target": target,
                        "max_severity": severity,
                        "count": 0,
                        "priority_score": 0,
                        "sample_actions": [],
                        "runs": [],
                    },
                )
                bucket["count"] += 1
                if SEVERITY_WEIGHT.get(severity, 0) > SEVERITY_WEIGHT.get(bucket["max_severity"], 0):
                    bucket["max_severity"] = severity
                bucket["priority_score"] += SEVERITY_WEIGHT.get(severity, 1)
                if action and action not in bucket["sample_actions"] and len(bucket["sample_actions"]) < 3:
                    bucket["sample_actions"].append(action)
                if run_label not in bucket["runs"]:
                    bucket["runs"].append(run_label)

    candidates = sorted(
        grouped_uncovered.values(),
        key=lambda item: (-item["priority_score"], -item["count"], item["topic"]),
    )
    removable = [entry["rule_id"] for entry in catalog if entry.get("removable_if_upstream_fixed")]
    return {
        "schema_version": 1,
        "tool": "review_to_contract.py",
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "review_dirs_scanned": len(review_dirs),
        "packets_scanned": packets_scanned,
        "findings_scanned": findings_scanned,
        "already_covered_by_static_contract": dict(sorted(covered_counts.items())),
        "left_shift_candidates": candidates,
        "upstream_patch_inventory": {
            "total_rules": len(catalog),
            "removable_if_upstream_fixed": removable,
            "permanent_hard_boundaries": [
                entry["rule_id"] for entry in catalog if not entry.get("removable_if_upstream_fixed")
            ],
        },
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Review-to-Contract Left-Shift Report",
        "",
        f"- Generated UTC: `{report['generated_utc']}`",
        f"- Review dirs: {report['review_dirs_scanned']}, packets: {report['packets_scanned']}, findings: {report['findings_scanned']}",
        "",
        "## Covered by Static Contract",
    ]
    covered = report.get("already_covered_by_static_contract") or {}
    if covered:
        for rid, count in covered.items():
            lines.append(f"- `{rid}`: {count} hit(s)")
    else:
        lines.append("- None")
    lines.extend(["", "## Left-Shift Candidates (Blocker / Major Uncovered)"])
    candidates = report.get("left_shift_candidates") or []
    if candidates:
        for item in candidates:
            lines.append(
                f"- **[score={item['priority_score']} | {item['max_severity']} x{item['count']}]** "
                f"{item['topic']} -> `{item['suggested_target']}`"
            )
    else:
        lines.append("- None")
    inv = report["upstream_patch_inventory"]
    lines.extend(
        [
            "",
            "## Compat Contract Patch Inventory",
            f"- Removable when upstream fixes (`{len(inv['removable_if_upstream_fixed'])}`): `{', '.join(inv['removable_if_upstream_fixed'])}`",
            f"- Permanent hard boundaries (`{len(inv['permanent_hard_boundaries'])}`): `{', '.join(inv['permanent_hard_boundaries'])}`",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze review handoffs and emit left-shift contract candidates.")
    parser.add_argument("--projects-root", type=Path, default=ROOT / "projects")
    parser.add_argument("--run-dir", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--md-out", type=Path, default=None)
    args = parser.parse_args(argv)

    report = analyze_reviews(projects_root=args.projects_root, run_dir=args.run_dir)
    if args.out is not None:
        out_p = args.out.expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.md_out is not None:
        md_p = args.md_out.expanduser().resolve()
        md_p.parent.mkdir(parents=True, exist_ok=True)
        md_p.write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
