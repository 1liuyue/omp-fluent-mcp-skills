"""Static architecture and universality guardrails for omp-rebuild."""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"

_FORBIDDEN_UNIVERSALITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("windows_abs_path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\[^\s\"'`]+")),
    ("unc_path", re.compile(r"(?<!:)\\\\[A-Za-z0-9_.-]+\\[^\s\"'`]+")),
    ("project_slug_ref", re.compile(r"\bprojects(?:/|\\)(?!_template\b|<slug>\b|\*)[A-Za-z0-9_.-]+")),
    ("license_endpoint", re.compile(r"\b\d{2,5}@[A-Za-z0-9._-]+\.[A-Za-z]{2,}\b")),
    ("server_info_ref", re.compile(r"(?i)\bserver[-_]?info\.(txt|json|dat|log)\b")),
)


def _check_no_sys_path_mutation(violations: list[dict[str, str]]) -> None:
    for py_file in sorted(SRC_DIR.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                for name in names:
                    if name.split(".")[0] in {"projects", "demo", "tests", "benchmarks"}:
                        violations.append({"rule": "G3_reverse_import", "file": py_file.relative_to(ROOT).as_posix(),
                                           "detail": f"line {node.lineno}: forbidden dependency {name}"})
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in {"insert", "append", "extend"}:
                    val = node.func.value
                    if (
                        isinstance(val, ast.Attribute)
                        and val.attr == "path"
                        and isinstance(val.value, ast.Name)
                        and val.value.id == "sys"
                    ):
                        violations.append(
                            {
                                "rule": "G2_no_sys_path",
                                "file": py_file.relative_to(ROOT).as_posix(),
                                "detail": f"line {node.lineno}: forbidden sys.path.{node.func.attr}() inside src/",
                            }
                        )


def _check_universality(violations: list[dict[str, str]]) -> None:
    scan_roots = [ROOT / "src", ROOT / "scripts", ROOT / "skills", ROOT / "memory"]
    self_path = Path(__file__).resolve()
    for base in scan_roots:
        if not base.is_dir():
            continue
        for file_path in sorted(base.rglob("*")):
            if not file_path.is_file() or file_path.resolve() == self_path:
                continue
            if file_path.suffix.lower() not in {".py", ".md", ".json", ".yaml", ".yml"}:
                continue
            if "__pycache__" in file_path.parts:
                continue
            text = file_path.read_text(encoding="utf-8", errors="replace")
            for label, pattern in _FORBIDDEN_UNIVERSALITY_PATTERNS:
                match = pattern.search(text)
                if match:
                    violations.append(
                        {
                            "rule": f"G3_universality_{label}",
                            "file": file_path.relative_to(ROOT).as_posix(),
                            "detail": f"matched forbidden pattern {label}: {match.group(0)!r}",
                        }
                    )


_VERDICT_LITERALS = frozenset({"PASS", "EVIDENCE-COMPLETE", "FAIL", "FAIL-ACCEPTED", "UNKNOWN", "N/A", "BLOCKED"})


def _check_verdict_literals(violations: list[dict[str, str]]) -> None:
    verdicts_file = (SRC_DIR / "omp_platform" / "verdicts.py").resolve()
    for py_file in sorted(SRC_DIR.rglob("*.py")):
        if py_file.resolve() == verdicts_file:
            continue
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and "verdict" in target.id.lower():
                        if isinstance(node.value, ast.Constant) and node.value.value in _VERDICT_LITERALS:
                            violations.append(
                                {
                                    "rule": "G1_verdict_literal",
                                    "file": py_file.relative_to(ROOT).as_posix(),
                                    "detail": f"line {node.lineno}: hardcoded verdict literal {node.value.value!r}; import from omp_platform.verdicts",
                                }
                            )
            elif isinstance(node, ast.AnnAssign):
                if (
                    isinstance(node.target, ast.Name)
                    and "verdict" in node.target.id.lower()
                    and isinstance(node.value, ast.Constant)
                    and node.value.value in _VERDICT_LITERALS
                ):
                    violations.append(
                        {
                            "rule": "G1_verdict_literal",
                            "file": py_file.relative_to(ROOT).as_posix(),
                            "detail": f"line {node.lineno}: hardcoded annotated verdict literal {node.value.value!r}; import from omp_platform.verdicts",
                        }
                    )
            elif isinstance(node, ast.keyword):
                if (
                    node.arg
                    and "verdict" in node.arg.lower()
                    and isinstance(node.value, ast.Constant)
                    and node.value.value in _VERDICT_LITERALS
                ):
                    violations.append(
                        {
                            "rule": "G1_verdict_literal",
                            "file": py_file.relative_to(ROOT).as_posix(),
                            "detail": f"line {node.value.lineno}: hardcoded verdict keyword argument {node.value.value!r}; import from omp_platform.verdicts",
                        }
                    )
            elif isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if (
                        isinstance(k, ast.Constant)
                        and isinstance(k.value, str)
                        and "verdict" in k.value.lower()
                        and isinstance(v, ast.Constant)
                        and v.value in _VERDICT_LITERALS
                    ):
                        violations.append(
                            {
                                "rule": "G1_verdict_literal",
                                "file": py_file.relative_to(ROOT).as_posix(),
                                "detail": f"line {v.lineno}: hardcoded verdict dict value {v.value!r}; import from omp_platform.verdicts",
                            }
                        )


def _expr_references_os_environ(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if (
            isinstance(child, ast.Attribute)
            and child.attr == "environ"
            and isinstance(child.value, ast.Name)
            and child.value.id == "os"
        ):
            return True
    return False


def _check_no_raw_subprocess_env(violations: list[dict[str, str]]) -> None:
    subprocess_funcs = {"run", "Popen", "call", "check_call", "check_output"}
    for py_file in sorted(SRC_DIR.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in subprocess_funcs
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
            ):
                for kw in node.keywords:
                    if kw.arg == "env" and _expr_references_os_environ(kw.value):
                        violations.append(
                            {
                                "rule": "G4_subprocess_raw_env",
                                "file": py_file.relative_to(ROOT).as_posix(),
                                "detail": (
                                    f"line {node.lineno}: subprocess.{node.func.attr}() passes raw os.environ; "
                                    "use omp_platform.security.build_minimal_env() instead"
                                ),
                            }
                        )


_RETIRED_FILES = (
    "src/omp_platform/tx/simulation_spec.py",
    "src/omp_platform/tx/single_fluid.py",
    "src/omp_platform/tx/regional_spec.py",
    "src/omp_platform/tx/regional_setup.py",
    "src/omp_platform/tx/spec_upgrade.py",
    "src/omp_platform/tx/udf.py",
    "src/omp_platform/post/regional_balance.py",
    "src/omp_platform/post/regional_reference.py",
    "src/pyfluent_mcp_compat/backends/steady.py",
    "src/pyfluent_mcp_compat/backends/regional.py",
    "src/pyfluent_mcp_compat/operation_qualification.py",
    "src/pyfluent_mcp_compat/regional_qualification.py",
)
_RETIRED_MODULES = {p.removeprefix("src/").removesuffix(".py").replace("/", ".") for p in _RETIRED_FILES}
_RETIRED_NAMES = {name.rsplit(".", 1)[1] for name in _RETIRED_MODULES} - {"udf", "regional", "steady"}


def _retired_module(name: str) -> bool:
    parts = name.split(".")
    return bool(_RETIRED_NAMES.intersection(parts)) or any(
        (parent, child) in {("tx", "udf"), ("backends", "regional"), ("backends", "steady")}
        for parent, child in zip(parts, parts[1:])
    )


def _check_import_boundaries(violations: list[dict[str, str]]) -> None:
    def reject(path, detail):
        violations.append(dict(rule="G5_no_legacy_dual_track", file=path.relative_to(ROOT).as_posix(),
                               detail=detail))

    for rel in _RETIRED_FILES:
        path = ROOT / rel
        if path.exists() or path.is_symlink():
            reject(path, "retired module restored")
    demo_sources = []
    for base, dirs, files in (ROOT / "demo").walk():
        if ".runs" in dirs:
            dirs.remove(".runs")
        if "legacy_spec.json" in files:
            reject(base / "legacy_spec.json", "retired demo specification restored")
        demo_sources.extend(base / name for name in files if name.endswith(".py"))

    for folder in ("src", "scripts", "demo"):
        sources = demo_sources if folder == "demo" else (ROOT / folder).rglob("*.py")
        for path in sorted(sources):
            package = path.relative_to(ROOT / folder).parts[:-1]
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    prefix = package[:max(0, len(package) + 1 - node.level)] if node.level else ()
                    base = ".".join((*prefix, node.module or "")).rstrip(".")
                    names = [base] if _retired_module(base) else [
                        f"{base}.{alias.name}" for alias in node.names]
                else:
                    continue
                if folder == "src" and package[:1] == ("omp_platform",):
                    ports = path == SRC_DIR / "omp_platform/execution/ports.py"
                    for name in names:
                        parts = name.split(".")
                        if (parts[0] in {"pyfluent_mcp_compat", "ansys"} or
                                ports and {"local_executor", "remote_contract"}.intersection(parts)):
                            violations.append(dict(
                                rule="G6_execution_isolation", file=path.relative_to(ROOT).as_posix(),
                                detail=f"line {node.lineno}: forbidden import {name}"))
                for name in names:
                    if _retired_module(name):
                        reject(path, f"line {node.lineno}: forbidden import {name}")



def main() -> int:
    violations: list[dict[str, str]] = []
    _check_verdict_literals(violations)
    _check_no_sys_path_mutation(violations)
    _check_universality(violations)
    _check_no_raw_subprocess_env(violations)
    _check_import_boundaries(violations)
    report = {
        "schema_version": 1,
        "tool": "check_architecture.py",
        "status": "PASS" if not violations else "FAIL",
        "violation_count": len(violations),
        "violations": violations,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
