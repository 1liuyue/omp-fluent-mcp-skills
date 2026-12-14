"""Audit runs/ hygiene, detect unreferenced clutter, and clean runs/_scratch/ (stdlib only)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
from typing import Any


ALLOWED_ROOT_FILES = frozenset({"README.md", "workspace-verification.json", "profile-verification.json"})
SCRATCH_DIR_NAME = "_scratch"
EPHEMERAL_PREFIXES = ("smoke-", "drill-", "verify-", "tmp-", "workspace-check-")
SCAN_ROOTS = ("tests", "scripts", "omp_platform", "mcp-compat", "projects", "docs", "web", ".omp/skills", ".omp/agents", "README.md", "AGENTS.md")
TEXT_SUFFIXES = frozenset({".py", ".md", ".json", ".txt", ".yml", ".yaml", ".ps1", ".vbs"})
ALLOWED_TOP_LEVEL_ENTRIES = frozenset({
    ".agents",
    ".githooks",
    ".github",
    ".claude",
    ".git",
    ".gitignore",
    ".mcp.example.json",
    ".mcp.json",
    ".omp",
    ".python-version",
    ".venv",
    ".venv-dpf",
    ".venv-workbench",
    ".vscode",
    "AGENTS.md",
    "GLOSSARY.md",
    "LICENSE",
    "README.md",
    "docs",
    "mcp-compat",
    "omp_platform",
    "projects",
    "runs",
    "scripts",
    "tests",
    "web",
})


def _dir_stats(path: Path) -> tuple[int, int, float]:
    total_bytes = 0
    h5_count = 0
    latest_mtime = path.stat().st_mtime
    for item in path.rglob("*"):
        if item.is_file():
            stat = item.stat()
            total_bytes += stat.st_size
            latest_mtime = max(latest_mtime, stat.st_mtime)
            if item.name.endswith(".h5"):
                h5_count += 1
    return total_bytes, h5_count, latest_mtime


def _collect_reference_corpus(workspace: Path) -> list[tuple[str, str]]:
    """Read maintained source/test/doc files outside runs/, archive/, and audit_runs.py."""
    corpus: list[tuple[str, str]] = []
    self_resolved = Path(__file__).resolve()
    for rel_root in SCAN_ROOTS:
        root = workspace / rel_root
        if not root.exists():
            continue
        candidates = [root] if root.is_file() else sorted(root.rglob("*"))
        for item in candidates:
            if not item.is_file() or "__pycache__" in item.parts:
                continue
            if item.suffix.lower() not in TEXT_SUFFIXES:
                continue
            if item.resolve() == self_resolved or item.relative_to(workspace).as_posix() == "scripts/audit_runs.py":
                continue
            corpus.append((
                item.relative_to(workspace).as_posix(),
                item.read_text(encoding="utf-8", errors="ignore"),
            ))
    return corpus


def audit_runs(workspace: Path, *, max_ephemeral_days: float = 3.0) -> dict[str, Any]:
    workspace = workspace.resolve()
    runs_dir = workspace / "runs"
    now_ts = datetime.now(timezone.utc).timestamp()
    corpus = _collect_reference_corpus(workspace)

    root_entries: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []

    if runs_dir.is_dir():
        for entry in sorted(runs_dir.iterdir(), key=lambda p: p.name):
            if entry.is_file():
                size = entry.stat().st_size
                if entry.name in ALLOWED_ROOT_FILES:
                    root_entries.append({"name": entry.name, "kind": "file", "category": "allowed_root_file", "bytes": size})
                else:
                    record = {"name": entry.name, "kind": "file", "category": "stray_root_file", "bytes": size}
                    root_entries.append(record)
                    violations.append({"code": "stray_root_file", "path": f"runs/{entry.name}", "bytes": size})
                continue

            if entry.name == SCRATCH_DIR_NAME:
                children = sorted(entry.iterdir(), key=lambda p: p.name)
                total_bytes, _, _ = _dir_stats(entry)
                child_names = [c.name for c in children]
                root_entries.append({
                    "name": entry.name,
                    "kind": "dir",
                    "category": "scratch",
                    "child_count": len(child_names),
                    "children": child_names,
                    "bytes": total_bytes,
                })
                if child_names:
                    violations.append({
                        "code": "non_empty_scratch",
                        "path": f"runs/{SCRATCH_DIR_NAME}",
                        "children": child_names,
                        "bytes": total_bytes,
                    })
                continue

            total_bytes, h5_count, _ = _dir_stats(entry)
            refs = [rel for rel, txt in corpus if entry.name in txt]
            if refs:
                root_entries.append({
                    "name": entry.name,
                    "kind": "dir",
                    "category": "protected_referenced",
                    "bytes": total_bytes,
                    "h5_count": h5_count,
                    "reference_count": len(refs),
                    "sample_references": refs[:5],
                })
            else:
                root_entries.append({
                    "name": entry.name,
                    "kind": "dir",
                    "category": "unreferenced_root_dir",
                    "bytes": total_bytes,
                    "h5_count": h5_count,
                })
                violations.append({
                    "code": "unreferenced_root_dir",
                    "path": f"runs/{entry.name}",
                    "bytes": total_bytes,
                })

    projects_summary: list[dict[str, Any]] = []
    projects_dir = workspace / "projects"
    if projects_dir.is_dir():
        for proj in sorted(projects_dir.iterdir(), key=lambda p: p.name):
            if not proj.is_dir() or proj.name == "_template":
                continue
            proj_runs = proj / "runs"
            if not proj_runs.is_dir():
                continue
            run_count = 0
            proj_h5 = 0
            proj_bytes = 0
            for item in sorted(proj_runs.iterdir(), key=lambda p: p.name):
                if not item.is_dir():
                    continue
                run_count += 1
                size, h5_count, latest_mtime = _dir_stats(item)
                proj_h5 += h5_count
                proj_bytes += size
                age_days = (now_ts - latest_mtime) / 86400.0
                if item.name.startswith(EPHEMERAL_PREFIXES) and age_days > max_ephemeral_days:
                    violations.append({
                        "code": "stale_project_ephemeral",
                        "path": f"projects/{proj.name}/runs/{item.name}",
                        "age_days": round(age_days, 2),
                        "bytes": size,
                    })
            projects_summary.append({
                "project": proj.name,
                "run_count": run_count,
                "h5_count": proj_h5,
                "mb": round(proj_bytes / (1024 * 1024), 2),
            })

    return {
        "schema_version": 1,
        "status": "PASS" if not violations else "WARN",
        "workspace": str(workspace),
        "checked_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "root_runs": root_entries,
        "projects": projects_summary,
        "violations": violations,
    }


def clean_scratch(workspace: Path, *, apply: bool) -> dict[str, Any]:
    scratch = workspace.resolve() / "runs" / SCRATCH_DIR_NAME
    if not scratch.exists():
        return {"status": "ok", "scratch_exists": False, "dry_run": not apply, "targets": [], "removed_count": 0, "freed_bytes": 0}
    if not scratch.is_dir():
        raise RuntimeError(f"Expected directory at {scratch}")

    targets: list[dict[str, Any]] = []
    freed = 0
    for child in sorted(scratch.iterdir(), key=lambda p: p.name):
        size = child.stat().st_size if child.is_file() else _dir_stats(child)[0]
        targets.append({"path": f"runs/{SCRATCH_DIR_NAME}/{child.name}", "kind": "file" if child.is_file() else "dir", "bytes": size})
        freed += size
        if apply:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    return {
        "status": "ok",
        "scratch_exists": True,
        "dry_run": not apply,
        "targets": targets,
        "removed_count": len(targets) if apply else 0,
        "freed_bytes": freed,
    }


def audit_layout(workspace: Path) -> dict[str, Any]:
    ws = workspace.resolve()
    entries: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for entry in sorted(ws.iterdir(), key=lambda p: p.name):
        allowed = entry.name in ALLOWED_TOP_LEVEL_ENTRIES
        entries.append({
            "name": entry.name,
            "kind": "dir" if entry.is_dir() else "file",
            "allowed": allowed,
        })
        if not allowed:
            violations.append({
                "code": "unexpected_top_level",
                "path": entry.name,
                "kind": "dir" if entry.is_dir() else "file",
            })
    return {
        "schema_version": 1,
        "status": "PASS" if not violations else "WARN",
        "workspace": str(ws),
        "checked_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "top_level_entries": entries,
        "violations": violations,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit runs/ hygiene, top-level layout, and clean runs/_scratch/.")
    sub = parser.add_subparsers(dest="cmd")

    def add_audit_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--workspace", type=Path, default=Path("."))
        p.add_argument("--strict", action="store_true", help="Exit 1 if any hygiene violations exist")
        p.add_argument("--json", action="store_true", help="Print full JSON report")
        p.add_argument("--max-ephemeral-days", type=float, default=3.0)

    add_audit_flags(parser)
    p_audit = sub.add_parser("audit", help="Audit runs/ and projects/*/runs/")
    add_audit_flags(p_audit)

    p_layout = sub.add_parser("layout", help="Audit top-level workspace directory entries")
    p_layout.add_argument("--workspace", type=Path, default=Path("."))
    p_layout.add_argument("--strict", action="store_true", help="Exit 1 if any unexpected top-level entries exist")
    p_layout.add_argument("--json", action="store_true", help="Print full JSON report")

    p_clean = sub.add_parser("clean-scratch", help="Dry-run or clean children of runs/_scratch/")
    p_clean.add_argument("--workspace", type=Path, default=Path("."))
    p_clean.add_argument("--apply", action="store_true", help="Actually delete items inside runs/_scratch/")
    p_clean.add_argument("--json", action="store_true", help="Accepted for CLI consistency (always prints JSON)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.cmd == "clean-scratch":
        report = clean_scratch(args.workspace, apply=bool(args.apply))
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "layout":
        report = audit_layout(args.workspace)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(f"layout-audit: status={report['status']} entries={len(report['top_level_entries'])} violations={len(report['violations'])}")
            for v in report["violations"]:
                print(f"  ! {v['code']}: {v['path']}")
        return 1 if (args.strict and report["violations"]) else 0

    report = audit_runs(args.workspace, max_ephemeral_days=args.max_ephemeral_days)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"runs-audit: status={report['status']} root_entries={len(report['root_runs'])} violations={len(report['violations'])}")
        for item in report["root_runs"]:
            print(f"  - {item['category']}: runs/{item['name']} ({round(item['bytes'] / (1024 * 1024), 2)} MB)")
        for v in report["violations"]:
            print(f"  ! {v['code']}: {v['path']}")
    return 1 if (args.strict and report["violations"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
