"""Audit root-bound stack path references in maintained workspace text.

The audit answers one question: may the root stack inputs (case, data, STEP,
paper) and the root ``runs/`` / reproduction trees be moved without
breaking a maintained consumer?  It scans text sources only:

* workspace root ``*.md`` (``README.md``, ``AGENTS.md``)
* ``docs/``
* ``scripts/``
* ``projects/`` (excluding generated ``runs/`` trees)
* ``reproduction-2/`` and any retained ``reproduction/`` text

Environments (``.venv*``), binary inputs (``.h5``, ``.STEP``, ``.pdf``),
generated run trees (``runs/``), ``archive/``, ``references/`` and caches are
outside the scan.  A file whose suffix is maintained text but whose bytes do not
decode as UTF-8 makes the audit FAIL; it is never silently skipped.

The audit tool itself and its report are excluded from the scan so that pattern
literals and previous findings cannot feed back into the result.  Both the
requested ``--report`` path and the canonical
``projects/stack-legacy/reports/path-audit.json`` output are excluded.

Reference patterns (all root-bound):

* root ``runs/`` and root ``reproduction/`` directory tokens
* the four root stack input names
* absolute ``E:/case/omp-case`` (forward or backslash form)
* ``../``-prefixed root directories used by project files (``../../runs``)

Categories and the deterministic rule that produced them, evaluated in order:

``absolute-workspace-root``
    the reference is the absolute workspace root -> ``migration-blocker``
``delivery-provenance`` / ``frozen-artifact``
    explicit source fields in the retained delivery, or first-generation frozen text
    -> ``historical-evidence``. Current report links and rerun code are dependencies.
``absolute-path-reference``
    the reference sits inside any drive-absolute path -> ``migration-blocker``
``executable-default``
    maintained code (``scripts/``, ``projects/**/*.py|*.ps1``) -> ``legacy-default``
``manifest-declared-path``
    ``projects/<slug>/project.json`` -> ``allowed-policy-reference``
``documented-command``
    policy text inside a fenced code block -> ``legacy-default``
``cited-existing-evidence``
    policy text whose target already exists on disk -> ``historical-evidence``
``layout-role-declaration``
    markdown table row naming the legacy location -> ``allowed-policy-reference``
``retention-policy``
    policy text that declares the legacy location stays put -> ``allowed-policy-reference``
``policy-default``
    remaining policy text that still assumes the root layout -> ``legacy-default``

Unreadable maintained text fails the audit and blocks migration.
``move_allowed`` is false when any migration blocker exists, when an executable
holds an absolute reference, or when a report/reproduction artifact depends on
a root location.  The report is deterministic: no timestamps, findings sorted by
file then line then column.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any


DEFAULT_WORKSPACE = Path(__file__).resolve().parents[1]
TOOL_PATH = "scripts/audit_stack_paths.py"
DEFAULT_REPORT = "projects/stack-legacy/reports/path-audit.json"

ROOT_DOCUMENTS = ("README.md", "AGENTS.md")
SCAN_DIRECTORIES = ("docs", "scripts", "projects", ".omp/agents", ".omp/skills", "reproduction", "reproduction-2")
TEXT_SUFFIXES = {
    ".cfg", ".ini", ".json", ".md", ".ps1", ".py", ".toml", ".txt", ".typ", ".vbs", ".yaml", ".yml",
}
EXCLUDED_DIRECTORIES = {
    ".git", ".mypy_cache", ".pytest_cache", ".vscode",
    ".venv", ".venv-dpf", ".venv-pyfluent38", ".venv-workbench",
    "archive", "build", "dist", "node_modules", "references", "runs", "runtime", "__pycache__",
}
ROOT_INPUTS = (
    "stack(180w+80%).cas.h5",
    "stack(180w+80%).dat.h5",
    "stack_fluid_domain.STEP",
    "火电机组烟囱流场分析及流量测量方法研究.pdf",
)
ROOT_DIRECTORIES = ("runs", "reproduction")

RETAIN_MARKERS = ("保持原位", "保持原路径", "不得移动", "不再接收", "历史证据", "冻结", "职责", "单一来源")
PROJECT_SCOPE = re.compile(r"(?:项目自己的|本项目|项目内|projects/[^\s`\"']*/)\s*[`\"']?\s*$")

ABSOLUTE_ROOT = re.compile(r"(?i)(?<![0-9A-Za-z])E:(?:[\\/]{1,2})case(?:[\\/]{1,2})omp(?:-case)?(?![0-9A-Za-z_-])")
RELATIVE_ROOT = re.compile(r"(?:\.\.[\\/])+(?P<name>runs|reproduction)(?![0-9A-Za-z_])")
DIRECTORY_TOKEN = re.compile(r"(?<![0-9A-Za-z_.\\/-])(?P<name>runs|reproduction)")
JOINED_RUN = re.compile(r'''\bROOT\s*/\s*(["'])runs\1(?:\s*/\s*["'][^"'\n]+["'])+''')
JOINED_SEGMENT = re.compile(r'''["']([^"'\n]+)["']''')
PROVENANCE_FIELD = re.compile(r'(?:^|[{,])\s*"([^"\\]+)"\s*:\s*"$')
DRIVE_TOKEN = re.compile(r"(?i)^[A-Za-z]:(?:[\\/][^\s`\"'|]*)?$")

POLICY_ROLES = {"policy-root", "policy-docs", "project-policy"}
PATH_DELIMITERS = set(" \t`\"'|,;，。、：）")
KIND_PRIORITY = {
    "workspace-absolute": 0,
    "relative-root-runs": 1,
    "relative-root-reproduction": 1,
    "root-runs": 2,
    "root-reproduction": 2,
    "root-input": 3,
}
CATEGORIES = ("legacy-default", "historical-evidence", "migration-blocker", "allowed-policy-reference")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help=f"report path, resolved against --workspace when relative (default: {DEFAULT_REPORT})",
    )
    return parser.parse_args(argv)


def role_for(relative: Path) -> str:
    parts = relative.parts
    if len(parts) == 1:
        return "policy-root" if relative.suffix.lower() == ".md" else "other"
    top = parts[0]
    if top == "docs":
        return "policy-docs"
    if top == "scripts":
        return "executable"
    if top == "projects":
        if relative.name == "project.json":
            return "manifest"
        return "executable" if relative.suffix.lower() in {".py", ".ps1"} else "project-policy"
    if top == "reproduction-2":
        return "delivery-executable" if relative.suffix.lower() in {".py", ".ps1"} else "delivery"
    if top == "reproduction":
        return "frozen"
    return "other"


def is_report_file(relative: Path) -> bool:
    parts = relative.parts
    if parts[0] not in {"reproduction", "reproduction-2"} or relative.suffix.lower() != ".md":
        return False
    if "report" in relative.name.lower():
        return True
    return any(part.lower().startswith("report") for part in parts[1:-1])


def delivery_provenance(relative: Path, before: str) -> bool:
    if relative.parts[0] != "reproduction-2" or relative.suffix.lower() != ".json":
        return False
    field = PROVENANCE_FIELD.search(before)
    if field is None:
        return False
    key = field[1]
    if relative.as_posix() == "reproduction-2/cases/manifest.json":
        return key in {"source_path", "run_record", "measured_by_run"}
    return relative.name.endswith("receipt.json") and key in {"case", "data"}


def source_files(workspace: Path, excluded: set[Path]) -> list[Path]:
    candidates: list[Path] = []
    for name in ROOT_DOCUMENTS:
        path = workspace / name
        if path.is_file():
            candidates.append(path)
    for path in sorted(workspace.glob("*.md")):
        if path.is_file() and path not in candidates:
            candidates.append(path)
    for name in SCAN_DIRECTORIES:
        root = workspace / name
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(workspace)
            if set(relative.parts) & EXCLUDED_DIRECTORIES:
                continue
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            candidates.append(path)

    kept: list[Path] = []
    for path in candidates:
        if path.resolve() in excluded:
            continue
        kept.append(path)
    return kept


def excluded_labels(workspace: Path, excluded: set[Path]) -> list[str]:
    labels: list[str] = []
    for path in excluded:
        try:
            labels.append(path.relative_to(workspace).as_posix())
        except ValueError:
            labels.append(path.as_posix())
    return sorted(labels)


def path_end(line: str, start: int) -> int:
    depth = 0
    position = start
    while position < len(line):
        char = line[position]
        if char in PATH_DELIMITERS:
            break
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                break
            depth -= 1
        position += 1
    return position


def normalize_path_text(text: str) -> str:
    cleaned = re.sub(r"\\+", "/", text)
    cleaned = re.sub(r"/+", "/", cleaned)
    return cleaned.rstrip("/").rstrip(".").rstrip("，。、")


def trim_placeholder(cleaned: str) -> str:
    indexes = [index for index in (cleaned.find("*"), cleaned.find("<"), cleaned.find("{")) if index != -1]
    return cleaned[: min(indexes)] if indexes else cleaned


def target_exists(workspace: Path, relative: Path, kind: str, text: str) -> bool | None:
    cleaned = trim_placeholder(normalize_path_text(text)).rstrip("/")
    if not cleaned:
        return None
    if kind in {"root-runs", "root-reproduction"} and cleaned == kind[5:]:
        return None
    try:
        if kind == "workspace-absolute":
            candidate = Path(cleaned)
        elif kind.startswith("relative-root"):
            candidate = (workspace / relative).parent / cleaned
        else:
            candidate = workspace / cleaned
        return candidate.exists()
    except OSError:
        return None


def drive_absolute(before: str) -> bool:
    fragment = before
    for index in range(len(fragment) - 1, -1, -1):
        if fragment[index] in PATH_DELIMITERS or fragment[index] in "()[]<>":
            fragment = fragment[index + 1 :]
            break
    return bool(DRIVE_TOKEN.match(fragment))


def line_spans(line: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for match in ABSOLUTE_ROOT.finditer(line):
        spans.append((match.start(), path_end(line, match.end()), "workspace-absolute"))
    for match in RELATIVE_ROOT.finditer(line):
        spans.append((match.start(), path_end(line, match.end()), f"relative-root-{match.group('name')}"))
    for match in DIRECTORY_TOKEN.finditer(line):
        end = match.end()
        if end < len(line) and line[end] not in "/\\\"'`":
            continue
        spans.append((match.start(), path_end(line, end), f"root-{match.group('name')}"))
    for name in ROOT_INPUTS:
        start = line.find(name)
        while start != -1:
            prefix = line[:start]
            if not prefix.endswith((
                "projects/stack-legacy/inputs/",
                "projects\\stack-legacy\\inputs\\",
                "../stack-legacy/inputs/",
                "..\\stack-legacy\\inputs\\",
                "inputs/",
                "inputs\\",
            )):
                spans.append((start, start + len(name), "root-input"))
            start = line.find(name, start + len(name))
    return spans


def dedupe(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    ordered = sorted(spans, key=lambda span: (KIND_PRIORITY[span[2]], span[0]))
    kept: list[tuple[int, int, str]] = []
    for span in ordered:
        if any(not (span[1] <= other[0] or span[0] >= other[1]) for other in kept):
            continue
        kept.append(span)
    return sorted(kept, key=lambda span: span[0])


def classify(
    role: str,
    kind: str,
    line: str,
    before: str,
    in_fence: bool,
    target: bool | None,
) -> tuple[str, str, bool]:
    absolute = kind == "workspace-absolute" or drive_absolute(before)
    if kind == "workspace-absolute":
        return "migration-blocker", "absolute-workspace-root", True
    if role == "frozen":
        return "historical-evidence", "frozen-artifact", absolute
    if absolute:
        return "migration-blocker", "absolute-path-reference", True
    if role == "executable":
        return "legacy-default", "executable-default", False
    if role == "manifest":
        return "allowed-policy-reference", "manifest-declared-path", False
    if in_fence:
        return "legacy-default", "documented-command", False
    if target is True:
        return "historical-evidence", "cited-existing-evidence", False
    if line.lstrip().startswith("|"):
        return "allowed-policy-reference", "layout-role-declaration", False
    if any(marker in line for marker in RETAIN_MARKERS):
        return "allowed-policy-reference", "retention-policy", False
    return "legacy-default", "policy-default", False


def project_local(role: str, before: str, line: str) -> bool:
    if role in {"policy-root", "policy-docs"}:
        return bool(PROJECT_SCOPE.search(before))
    if role == "project-policy":
        return "../../" not in line and "..\\..\\" not in line and "根目录" not in line
    return False


def is_root_directory_kind(kind: str) -> bool:
    return kind in {"root-runs", "root-reproduction"}


def audit_file(workspace: Path, path: Path) -> tuple[list[dict[str, Any]], str | None, int | None]:
    relative = path.relative_to(workspace)
    relative_text = relative.as_posix()
    role = role_for(relative)
    try:
        raw = path.read_bytes()
    except OSError as error:
        return [], f"{relative_text}: unreadable ({error.__class__.__name__}: {error})", None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        return [], f"{relative_text}: not UTF-8 text ({error})", None

    findings: list[dict[str, Any]] = []
    in_fence = False
    numbered = text.splitlines()
    for number, line in enumerate(numbered, start=1):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        joined_paths = list(JOINED_RUN.finditer(line)) if role == "delivery-executable" else []
        for joined in joined_paths:
            root_relative = "/".join(JOINED_SEGMENT.findall(joined[0]))
            findings.append({
                "category": "migration-blocker", "rule": "delivery-executable-input",
                "kind": "root-runs", "file": relative_text, "line": number,
                "column": joined.start() + 1, "match": root_relative,
                "excerpt": line.strip()[:240], "role": role, "absolute": False,
                "target_exists": (workspace / root_relative).exists(), "report": False,
            })
        for start, end, kind in dedupe(line_spans(line)):
            if any(joined.start() <= start < joined.end() for joined in joined_paths):
                continue
            before = line[:start]
            if is_root_directory_kind(kind) and project_local(role, before, line):
                continue
            target = target_exists(workspace, relative, kind, line[start:end])
            category, rule, absolute = classify(role, kind, line, before, in_fence, target)
            if delivery_provenance(relative, before):
                category, rule = "historical-evidence", "delivery-provenance"
            elif role == "delivery-executable" or (role == "delivery" and in_fence):
                category, rule = "migration-blocker", "delivery-executable-input"
            elif role == "delivery" and not is_report_file(relative):
                category, rule = "migration-blocker", "unclassified-delivery-reference"
            findings.append({
                "category": category,
                "rule": rule,
                "kind": kind,
                "file": relative_text,
                "line": number,
                "column": start + 1,
                "match": line[start:end],
                "excerpt": line.strip()[:240],
                "role": role,
                "absolute": absolute,
                "target_exists": target,
                "report": is_report_file(relative),
            })
    return findings, None, len(numbered)


def blocker_report(findings: list[dict[str, Any]]) -> tuple[bool, dict[str, bool], list[dict[str, Any]]]:
    def pick(predicate) -> list[str]:
        return [item["id"] for item in findings if predicate(item)]

    reasons = [
        (
            "migration-blocker",
            "reference cannot be reconciled with a move without editing this source",
            pick(lambda item: item["category"] == "migration-blocker"),
        ),
        (
            "executable-absolute-path",
            "executable holds a machine-absolute reference to the workspace",
            pick(lambda item: item["role"] in {"executable", "delivery-executable"} and item["absolute"]),
        ),
        (
            "report-dependency",
            "report artifact references a root location",
            pick(lambda item: item["report"]),
        ),
        (
            "reproduction-dependency",
            "reproduction artifact has a root dependency or needs classification",
            pick(lambda item: item["role"] == "frozen" or (
                item["role"] == "delivery" and item["rule"] != "delivery-provenance"
            )),
        ),
    ]
    blockers = [
        {"code": code, "detail": detail, "count": len(ids), "findings": ids}
        for code, detail, ids in reasons
        if ids
    ]
    move_allowed = not blockers
    gate = {
        "no_migration_blocker": not any(item["category"] == "migration-blocker" for item in findings),
        "no_executable_absolute_reference": not any(
            item["role"] in {"executable", "delivery-executable"} and item["absolute"] for item in findings
        ),
        "no_report_or_reproduction_dependency": not any(
            item["report"] or item["role"] == "frozen" or (
                item["role"] == "delivery" and item["rule"] != "delivery-provenance"
            ) for item in findings
        ),
    }
    return move_allowed, gate, blockers


def build_report(
    workspace: Path,
    scanned: list[dict[str, Any]],
    skipped: list[str],
    findings: list[dict[str, Any]],
    errors: list[str],
) -> dict[str, Any]:
    ordered = sorted(findings, key=lambda item: (item["file"], item["line"], item["column"], item["kind"]))
    for index, item in enumerate(ordered, start=1):
        item["id"] = f"F{index:03d}"
    counts = {category: 0 for category in CATEGORIES}
    for item in ordered:
        counts[item["category"]] += 1
    counts["total"] = len(ordered)
    move_allowed, gate, blockers = blocker_report(ordered)
    if errors:
        blockers.append({"code": "audit-incomplete", "detail": "maintained text was not read",
                         "count": len(errors), "findings": []})
        move_allowed = False
    return {
        "schema_version": 1,
        "tool": TOOL_PATH,
        "status": "FAIL" if errors else "PASS",
        "workspace": workspace.as_posix(),
        "scope": {
            "scan_roots": list(ROOT_DOCUMENTS) + list(SCAN_DIRECTORIES),
            "text_suffixes": sorted(TEXT_SUFFIXES),
            "excluded_directories": sorted(EXCLUDED_DIRECTORIES),
            "excluded_files": skipped,
            "pattern_kinds": {
                "root-runs": "root runs/ directory token",
                "root-reproduction": "root reproduction/ directory token",
                "root-input": "one of the four root stack input names",
                "workspace-absolute": "absolute E:/case/omp-case prefix",
                "relative-root-runs": "../-prefixed root runs/ (project consumers)",
                "relative-root-reproduction": "../-prefixed root reproduction/ (project consumers)",
            },
            "categories": {
                "legacy-default": "maintained default or example still assumes the root layout",
                "historical-evidence": "citation of an existing run or frozen artifact",
                "migration-blocker": "machine-absolute path or declared root binding",
                "allowed-policy-reference": "policy text or manifest that sanctions the legacy location",
            },
            "scanned_files": len(scanned),
            "files": scanned,
        },
        "counts": counts,
        "move_allowed": move_allowed,
        "move_gate": gate,
        "blockers": blockers,
        "findings": ordered,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    workspace = args.workspace.resolve()
    if not workspace.is_dir():
        print(f"workspace is not a directory: {workspace}", file=sys.stderr)
        return 2
    report_path = (args.report or (workspace / DEFAULT_REPORT))
    if not report_path.is_absolute():
        report_path = workspace / report_path
    report_path = report_path.resolve()

    excluded = {
        report_path,
        (workspace / DEFAULT_REPORT).resolve(),
        (workspace / TOOL_PATH).resolve(),
    }
    files = source_files(workspace, excluded)
    skipped = excluded_labels(workspace, excluded)

    findings: list[dict[str, Any]] = []
    errors: list[str] = []
    scanned: list[dict[str, Any]] = []
    for path in files:
        file_findings, error, lines = audit_file(workspace, path)
        findings.extend(file_findings)
        if error:
            errors.append(error)
        relative = path.relative_to(workspace)
        scanned.append({"path": relative.as_posix(), "role": role_for(relative), "lines": lines})

    report = build_report(workspace, scanned, skipped, findings, errors)
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError as error:
        print(f"cannot write report {report_path}: {error}", file=sys.stderr)
        return 2

    print(json.dumps(
        {
            "status": report["status"],
            "move_allowed": report["move_allowed"],
            "findings": report["counts"]["total"],
            "report": str(report_path),
        },
        ensure_ascii=False,
    ))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
