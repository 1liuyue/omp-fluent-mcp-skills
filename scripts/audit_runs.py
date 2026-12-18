"""Audit runs/ hygiene, detect unreferenced clutter, and clean runs/_scratch/ (stdlib only)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any


ALLOWED_ROOT_FILES = frozenset({"README.md", "workspace-verification.json", "profile-verification.json"})
SCRATCH_DIR_NAME = "_scratch"
EPHEMERAL_PREFIXES = ("smoke-", "drill-", "verify-", "tmp-", "workspace-check-")
SCAN_ROOTS = ("benchmarks", "demo", "tests", "scripts", "packages", "skills", "projects", "docs", "web", ".omp/skills", ".omp/agents", "README.md", "AGENTS.md", "INSTALL.md", "QUICKSTART.md")
TEXT_SUFFIXES = frozenset({".py", ".md", ".json", ".txt", ".yml", ".yaml", ".ps1", ".vbs"})
ALLOWED_TOP_LEVEL_ENTRIES = frozenset({
    ".agents",
    ".githooks",
    ".github",
    ".claude",
    ".git",
    ".gitattributes",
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
    "INSTALL.md",
    "QUICKSTART.md",
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "CITATION.cff",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "ROADMAP.md",
    "SECURITY.md",
    "SUPPORT.md",
    "benchmarks",
    "demo",
    "docs",
    "packages",
    "projects",
    "runs",
    "scripts",
    "skills",
    "tests",
    "web",
})


def _git_tracked_paths(workspace: Path) -> set[str] | None:
    """Tracked, non-ignored paths as POSIX relatives; ``None`` when git is unavailable."""
    try:
        completed = subprocess.run(
            ["git", "-C", str(workspace), "ls-files", "-z"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return {chunk for chunk in completed.stdout.split("\0") if chunk}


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


def _shallow_mtime(path: Path) -> float:
    """Newest mtime of ``path`` and its direct children: enough to age a run directory."""
    latest = path.stat().st_mtime
    for item in path.iterdir():
        try:
            latest = max(latest, item.stat().st_mtime)
        except OSError:
            continue
    return latest


def _collect_reference_corpus(workspace: Path, tracked: set[str] | None = None) -> list[tuple[str, str]]:
    """Read maintained source/test/doc files outside runs/, archive/, and audit_runs.py.

    Tracked files only when git is available: ignored project data (``projects/*``,
    multi-GB ``runs/``) is not a documentation corpus and must not be walked by a hook.
    """
    if tracked is None:
        tracked = _git_tracked_paths(workspace)
    corpus: list[tuple[str, str]] = []
    self_rel = "scripts/audit_runs.py"

    if tracked is not None:
        candidates = sorted(
            rel
            for rel in tracked
            if rel != self_rel
            and "__pycache__" not in rel
            and Path(rel).suffix.lower() in TEXT_SUFFIXES
            and any(rel == root or rel.startswith(f"{root}/") for root in SCAN_ROOTS)
        )
        for rel in candidates:
            item = workspace / rel
            try:
                corpus.append((rel, item.read_text(encoding="utf-8", errors="ignore")))
            except OSError:
                continue
        return corpus

    self_resolved = Path(__file__).resolve()
    for rel_root in SCAN_ROOTS:
        root = workspace / rel_root
        if not root.exists():
            continue
        candidates_iter = [root] if root.is_file() else sorted(root.rglob("*"))
        for item in candidates_iter:
            if not item.is_file() or "__pycache__" in item.parts:
                continue
            if item.suffix.lower() not in TEXT_SUFFIXES:
                continue
            if item.resolve() == self_resolved or item.relative_to(workspace).as_posix() == self_rel:
                continue
            corpus.append((
                item.relative_to(workspace).as_posix(),
                item.read_text(encoding="utf-8", errors="ignore"),
            ))
    return corpus


def audit_runs(
    workspace: Path,
    *,
    max_ephemeral_days: float = 3.0,
    tracked_only: bool = False,
) -> dict[str, Any]:
    workspace = workspace.resolve()
    runs_dir = workspace / "runs"
    now_ts = datetime.now(timezone.utc).timestamp()
    tracked = _git_tracked_paths(workspace)
    corpus = _collect_reference_corpus(workspace, tracked)

    root_entries: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []

    if runs_dir.is_dir():
        for entry in sorted(runs_dir.iterdir(), key=lambda p: p.name):
            if entry.is_file():
                size = entry.stat().st_size
                if entry.name in ALLOWED_ROOT_FILES:
                    root_entries.append({"name": entry.name, "kind": "file", "category": "allowed_root_file", "bytes": size})
                else:
                    rel = f"runs/{entry.name}"
                    is_tracked = rel in (tracked or set())
                    record = {
                        "name": entry.name,
                        "kind": "file",
                        "category": "stray_root_file" if (is_tracked or not tracked_only) else "untracked_root_file",
                        "bytes": size,
                    }
                    root_entries.append(record)
                    if is_tracked or not tracked_only:
                        violations.append({"code": "stray_root_file", "path": rel, "bytes": size})
                continue

            if entry.name == SCRATCH_DIR_NAME:
                children = sorted(entry.iterdir(), key=lambda p: p.name)
                total_bytes, _, _ = _dir_stats(entry)
                child_names = [c.name for c in children]
                root_entries.append({
                    "name": entry.name,
                    "kind": "dir",
                    "category": "scratch_in_use" if (child_names and tracked_only) else "scratch",
                    "child_count": len(child_names),
                    "children": child_names,
                    "bytes": total_bytes,
                })
                if child_names and not tracked_only:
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
                if tracked_only:
                    latest_mtime = _shallow_mtime(item)
                    size = 0
                else:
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
        "tracked_only": tracked_only,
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


def audit_layout(workspace: Path, *, tracked_only: bool = False) -> dict[str, Any]:
    ws = workspace.resolve()
    tracked = _git_tracked_paths(ws) if tracked_only else None
    tracked_top = {rel.split("/", 1)[0] for rel in (tracked or set())}
    entries: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for entry in sorted(ws.iterdir(), key=lambda p: p.name):
        allowed = entry.name in ALLOWED_TOP_LEVEL_ENTRIES
        is_tracked = entry.name in tracked_top
        record = {
            "name": entry.name,
            "kind": "dir" if entry.is_dir() else "file",
            "allowed": allowed,
        }
        if tracked_only:
            record["tracked"] = is_tracked
        entries.append(record)
        if not allowed and (not tracked_only or is_tracked):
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
        "tracked_only": tracked_only,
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
        p.add_argument(
            "--tracked-only",
            action="store_true",
            help="Judge only git-tracked paths (hook/CI mode): untracked local scratch, "
                 "in-progress runs/_scratch and ignored project data never fail the gate.",
        )

    add_audit_flags(parser)
    p_audit = sub.add_parser("audit", help="Audit runs/ and projects/*/runs/")
    add_audit_flags(p_audit)

    p_layout = sub.add_parser("layout", help="Audit top-level workspace directory entries")
    p_layout.add_argument("--workspace", type=Path, default=Path("."))
    p_layout.add_argument("--strict", action="store_true", help="Exit 1 if any unexpected top-level entries exist")
    p_layout.add_argument("--json", action="store_true", help="Print full JSON report")
    p_layout.add_argument(
        "--tracked-only",
        action="store_true",
        help="Judge only git-tracked top-level entries (hook/CI mode).",
    )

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
        report = audit_layout(args.workspace, tracked_only=bool(args.tracked_only))
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(f"layout-audit: status={report['status']} entries={len(report['top_level_entries'])} violations={len(report['violations'])}")
            for v in report["violations"]:
                print(f"  ! {v['code']}: {v['path']}")
        return 1 if (args.strict and report["violations"]) else 0

    report = audit_runs(
        args.workspace,
        max_ephemeral_days=args.max_ephemeral_days,
        tracked_only=bool(args.tracked_only),
    )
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
