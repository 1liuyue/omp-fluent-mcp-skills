"""Static checks for architectural seams that previously regressed by duplication."""
from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "mcp-compat" / "src" / "pyfluent_mcp_compat"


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


def check(root: Path = ROOT) -> list[dict[str, object]]:
    problems = check_guarded_run(root / "omp_platform" / "guarded_run.py")
    problems.extend(check_tool_flux(root / "mcp-compat" / "src" / "pyfluent_mcp_compat" / "tool_flux.py"))
    problems.extend(check_package_names(root / "mcp-compat" / "src" / "pyfluent_mcp_compat"))
    problems.extend(check_transcript_core(root / "omp_platform" / "transcript_core.py"))
    return problems


def main() -> int:
    problems = check()
    print(json.dumps({"status": "FAIL" if problems else "PASS", "problems": problems}, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
