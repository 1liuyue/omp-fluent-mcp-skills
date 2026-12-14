"""Static checks for architectural seams that previously regressed by duplication."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "mcp-compat" / "src" / "pyfluent_mcp_compat"

PORTABLE_ADAPTER_MARKER = "omp-portable-adapter"

#: Producers whose run-bound writes are already routed through RunArtifactStore.
MIGRATED_RUN_PRODUCERS = (
    "omp_platform/figure_pipeline.py",
    "mcp-compat/src/pyfluent_mcp_compat/adapter_viz.py",
    "scripts/recovery_state_machine.py",
)

#: Wider set used for reporting; ES-4 producer migration is not enforced yet.
REPORTED_PRODUCERS = MIGRATED_RUN_PRODUCERS + (
    "omp_platform/guarded_run.py",
    "omp_platform/l4a_artifacts.py",
    "mcp-compat/src/pyfluent_mcp_compat/tool_control.py",
    "mcp-compat/src/pyfluent_mcp_compat/_workers/viz_runner.py",
    "scripts/figure_composer.py",
)

_DIRECT_WRITE_CALLS = frozenset(
    {"write_text", "write_bytes", "atomic_write_json", "write_derived_json"}
)


def _problem(path: Path, line: int, rule: str, message: str) -> dict[str, object]:
    return {"file": str(path), "line": line, "rule": rule, "message": message}


def check_guarded_run(path: Path) -> list[dict[str, object]]:
    problems = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"write_text", "write_bytes"}
        ):
            problems.append(_problem(path, node.lineno, "artifact-write-seam", "use RunArtifactStore for run artifacts"))
    return problems


def check_tool_flux(path: Path) -> list[dict[str, object]]:
    problems = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module == "tool_surface":
            for alias in node.names:
                if alias.name.startswith("_"):
                    problems.append(_problem(path, node.lineno, "report-executor-seam", "tool_flux must not import tool_surface internals"))
    return problems


def check_package_names(root: Path = PACKAGE_DIR) -> list[dict[str, object]]:
    banned = {"COMPANION_TOOL_SIDE_EFFECTS"}
    problems = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            name = getattr(node, "id", None) or getattr(node, "attr", None)
            if name in banned:
                problems.append(_problem(path, node.lineno, "catalog-single-source", f"obsolete duplicate table {name}"))
    return problems


def check_transcript_core(path: Path) -> list[dict[str, object]]:
    banned = {"RESIDUAL_ROW_RE", "RESIDUAL_HEADER_RE"}
    problems = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        for target in targets:
            if isinstance(target, ast.Name) and target.id in banned:
                problems.append(_problem(path, target.lineno, "portable-kernel-seam", f"duplicate transcript parser symbol {target.id}"))
    return problems


def _declares_portable_adapter(lines: list[str], lineno: int) -> bool:
    """Accept an explicit portable-adapter annotation on or just above a write."""
    return any(
        PORTABLE_ADAPTER_MARKER in line
        for line in lines[max(0, lineno - 5) : lineno]
    )


def report_run_artifact_direct_writes(
    root: Path = ROOT,
    *,
    paths: tuple[str, ...] | list[str] = REPORTED_PRODUCERS,
) -> dict[str, list[dict[str, object]]]:
    """Report producers that still write run artifacts outside the Store.

    This is a report, not an ES-4 enforcement gate: writes explicitly annotated
    with ``omp-portable-adapter`` are allowed because those outputs are portable
    composer/worker inputs rather than run evidence.
    """
    bypasses: list[dict[str, object]] = []
    portable: list[dict[str, object]] = []
    for relative in paths:
        path = root / relative
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else None
            )
            if name not in _DIRECT_WRITE_CALLS:
                continue
            entry = _problem(
                path,
                node.lineno,
                "run-artifact-direct-write",
                f"{name} bypasses RunArtifactStore",
            )
            if _declares_portable_adapter(lines, node.lineno):
                portable.append({**entry, "rule": "portable-adapter"})
            else:
                bypasses.append(entry)
    return {"bypasses": bypasses, "portable_adapters": portable}


def check(root: Path = ROOT) -> list[dict[str, object]]:
    problems = check_guarded_run(root / "omp_platform" / "guarded_run.py")
    problems.extend(check_tool_flux(root / "mcp-compat" / "src" / "pyfluent_mcp_compat" / "tool_flux.py"))
    problems.extend(check_package_names(root / "mcp-compat" / "src" / "pyfluent_mcp_compat"))
    problems.extend(check_transcript_core(root / "omp_platform" / "transcript_core.py"))
    # ES-3 enforces only the migrated figure/viz/recovery producers. The wider
    # ES-4 set stays report-only through --report-direct-writes.
    problems.extend(
        report_run_artifact_direct_writes(root, paths=MIGRATED_RUN_PRODUCERS)["bypasses"]
    )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report-direct-writes",
        action="store_true",
        help="report remaining run-artifact bypasses without failing (ES-4 is not enforced yet)",
    )
    args = parser.parse_args(argv)
    if args.report_direct_writes:
        report = report_run_artifact_direct_writes()
        print(json.dumps({"status": "REPORT", **report}, ensure_ascii=False, indent=2))
        return 0
    problems = check()
    print(json.dumps({"status": "FAIL" if problems else "PASS", "problems": problems}, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
