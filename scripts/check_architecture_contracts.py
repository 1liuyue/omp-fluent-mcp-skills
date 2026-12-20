"""Static checks for architectural seams that previously regressed by duplication."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
PACKAGE_DIR = PKG_SRC / "pyfluent_mcp_compat"

PORTABLE_ADAPTER_MARKER = "omp-portable-adapter"

#: Producers that own run-bound evidence persistence. Every one of them must
#: commit through ``RunArtifactStore``; a direct run-artifact write fails the
#: guard. Keep this list explicit so a new producer is a reviewable change.
RUN_BOUND_PRODUCERS = (
    "packages/omp-fluent-mcp/src/omp_platform/approved_transaction.py",
    "packages/omp-fluent-mcp/src/omp_platform/artifact_views.py",
    "packages/omp-fluent-mcp/src/omp_platform/figure_pipeline.py",
    "packages/omp-fluent-mcp/src/omp_platform/guarded_run.py",
    "packages/omp-fluent-mcp/src/omp_platform/human_summary.py",
    "packages/omp-fluent-mcp/src/omp_platform/l4a_artifacts.py",
    "packages/omp-fluent-mcp/src/omp_platform/preflight_bundle.py",
    "packages/omp-fluent-mcp/src/omp_platform/recovery_state_machine.py",
    "packages/omp-fluent-mcp/src/omp_platform/run_index.py",
    "packages/omp-fluent-mcp/src/omp_platform/render/figure_composer.py",
    "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/_workers/viz_runner.py",
    "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/adapter_viz.py",
    "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/error_receipt.py",
    "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/operations.py",
    "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/receipts.py",
    "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/tool_control.py",
    "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/tool_transaction.py",
    "scripts/migrate_run.py",
)

#: Explicit portable-adapter exceptions: these producers also emit portable
#: composer/worker inputs outside run evidence. A write is exempt only when the
#: file is listed here *and* the call carries ``omp-portable-adapter`` within
#: five lines above it, so an accidental run-artifact write still fails.
PORTABLE_ADAPTER_FILES = frozenset(
    {
        "packages/omp-fluent-mcp/src/omp_platform/artifact_views.py",
        "packages/omp-fluent-mcp/src/omp_platform/figure_pipeline.py",
        "packages/omp-fluent-mcp/src/omp_platform/recovery_state_machine.py",
        "packages/omp-fluent-mcp/src/omp_platform/run_index.py",
        "packages/omp-fluent-mcp/src/omp_platform/render/figure_composer.py",
        "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/_workers/viz_runner.py",
        "packages/omp-fluent-mcp/src/pyfluent_mcp_compat/adapter_viz.py",
    }
)

#: Explicit bootstrap exceptions: scripts that create a run before any Store exists.
BOOTSTRAP_FILES = frozenset(
    {
        "packages/omp-fluent-mcp/src/omp_platform/checks/init_run.py",
    }
)

#: Calls that write bytes outside the Evidence Store seam.
_DIRECT_WRITE_CALLS = frozenset(
    {
        "atomic_write_json",
        "atomic_write_text",
        "write_bytes",
        "write_derived_json",
        "write_text",
    }
)

_WRITE_MODE_FLAGS = frozenset("wx")


def _problem(path: Path, line: int, rule: str, message: str) -> dict[str, object]:
    return {"file": str(path), "line": line, "rule": rule, "message": message}


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _opens_for_write(node: ast.Call) -> bool:
    """True when an ``open`` call passes a mode that creates or truncates a file.

    ``Path.open`` takes the mode as its first argument while the builtin
    ``open`` takes the path first, so both call shapes are inspected.
    """
    positional = node.args[1:] if isinstance(node.func, ast.Name) else node.args
    mode: ast.expr | None = positional[0] if positional else None
    for keyword in node.keywords:
        if keyword.arg == "mode":
            mode = keyword.value
    if mode is None:
        return False
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and bool(
        _WRITE_MODE_FLAGS & set(mode.value)
    )


def _is_json_dump(node: ast.Call) -> bool:
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "dump"
        and isinstance(func.value, ast.Name)
        and func.value.id == "json"
    )


def _direct_write_name(node: ast.Call) -> str | None:
    """Return the direct-write call name for one AST call, or None."""
    if _is_json_dump(node):
        return "json.dump"
    name = _call_name(node)
    if name in _DIRECT_WRITE_CALLS:
        return name
    if name == "open" and _opens_for_write(node):
        return "open"
    return None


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
    paths: tuple[str, ...] | list[str] = RUN_BOUND_PRODUCERS,
    portable_files: frozenset[str] | set[str] = PORTABLE_ADAPTER_FILES,
    bootstrap_files: frozenset[str] | set[str] = BOOTSTRAP_FILES,
) -> dict[str, list[dict[str, object]]]:
    """Classify every direct write in the run-bound producer inventory.

    ``bypasses`` are failures: a run-bound producer wrote a run artifact outside
    the Evidence Store without an explicit whitelist exception. ``portable`` and
    ``bootstrap`` hold the allowed exceptions so the report stays auditable.
    """
    bypasses: list[dict[str, object]] = []
    portable: list[dict[str, object]] = []
    bootstrap: list[dict[str, object]] = []
    scanned = list(paths) + sorted(set(bootstrap_files) - set(paths))
    for relative in scanned:
        path = root / relative
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if not isinstance(node, ast.Call):
                continue
            name = _direct_write_name(node)
            if name is None:
                continue
            entry = _problem(
                path,
                node.lineno,
                "run-artifact-direct-write",
                f"{name} bypasses RunArtifactStore",
            )
            if relative in bootstrap_files:
                bootstrap.append({**entry, "rule": "bootstrap-adapter"})
            elif relative in portable_files and _declares_portable_adapter(lines, node.lineno):
                portable.append({**entry, "rule": "portable-adapter"})
            else:
                bypasses.append(entry)
    return {"bypasses": bypasses, "portable_adapters": portable, "bootstrap": bootstrap}


def _imports_store(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.ImportFrom):
            if any(alias.name == "RunArtifactStore" for alias in node.names):
                return True
        elif isinstance(node, ast.Import):
            if any(alias.name.endswith("evidence_io") for alias in node.names):
                return True
    return False


def check_producer_inventory(root: Path = ROOT) -> list[dict[str, object]]:
    """Every Evidence Store consumer with a direct write must be a known producer.

    A new module that imports ``RunArtifactStore`` and also writes files directly
    is invisible to :data:`RUN_BOUND_PRODUCERS`; this check fails closed instead
    of silently widening the unguarded surface.
    """
    problems: list[dict[str, object]] = []
    for relative in RUN_BOUND_PRODUCERS:
        if not (root / relative).is_file():
            problems.append(
                _problem(root / relative, 0, "producer-inventory", "listed run-bound producer does not exist")
            )
    listed = set(RUN_BOUND_PRODUCERS) | set(PORTABLE_ADAPTER_FILES) | set(BOOTSTRAP_FILES)
    for base in (
        root / "packages" / "omp-fluent-mcp" / "src" / "omp_platform",
        root / "packages" / "omp-fluent-mcp" / "src" / "pyfluent_mcp_compat",
        root / "scripts",
    ):
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            if relative in listed or not _imports_store(path):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
                if isinstance(node, ast.Call) and _direct_write_name(node) is not None:
                    problems.append(
                        _problem(
                            path,
                            node.lineno,
                            "producer-inventory",
                            "Store consumer with a direct write must be a run-bound producer or an explicit adapter",
                        )
                    )
                    break
    return problems


_FORBIDDEN_CORE_PATTERNS = (
    "E:\\case\\omp",
    "E:/case/omp",
    "e:\\case\\omp",
    "e:/case/omp",
    "projects/stack-legacy",
    "projects/absorber-chimney-precheck",
    "projects/thesis-ch",
    "1055@localhost",
)
_PORTABILITY_ALLOWLIST_SCRIPTS = frozenset({
    "audit_stack_paths.py",
    "check_architecture_contracts.py",
    "figure_qc.py",
})


def check_shared_layer_portability(pkg_src: Path, scripts_dir: Path | None = None) -> list[dict[str, object]]:
    """Refuse machine-bound, concrete-project paths, or hardcoded license endpoints in shared code."""
    problems: list[dict[str, object]] = []
    targets = [pkg_src] + ([scripts_dir] if scripts_dir is not None and scripts_dir.is_dir() else [])
    for target in targets:
        for path in sorted(target.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            if target == scripts_dir and path.name in _PORTABILITY_ALLOWLIST_SCRIPTS:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for lineno, line in enumerate(text.splitlines(), 1):
                for token in _FORBIDDEN_CORE_PATTERNS:
                    if token in line:
                        problems.append(
                            _problem(
                                path,
                                lineno,
                                "shared-layer-portability",
                                f"forbidden machine/project/license token {token!r} in shared layer",
                            )
                        )
                        break
    return problems


def check(root: Path = ROOT) -> list[dict[str, object]]:
    pkg_src = root / "packages" / "omp-fluent-mcp" / "src"
    problems = check_guarded_run(pkg_src / "omp_platform" / "guarded_run.py")
    problems.extend(check_tool_flux(pkg_src / "pyfluent_mcp_compat" / "tool_flux.py"))
    problems.extend(check_package_names(pkg_src / "pyfluent_mcp_compat"))
    problems.extend(check_transcript_core(pkg_src / "omp_platform" / "transcript_core.py"))
    problems.extend(report_run_artifact_direct_writes(root)["bypasses"])
    problems.extend(check_producer_inventory(root))
    problems.extend(check_shared_layer_portability(pkg_src, root / "scripts"))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report-direct-writes",
        action="store_true",
        help="print the classified direct-write report (bypasses, portable and bootstrap exceptions)",
    )
    args = parser.parse_args(argv)
    if args.report_direct_writes:
        report = report_run_artifact_direct_writes()
        status = "FAIL" if report["bypasses"] else "PASS"
        print(json.dumps({"status": status, **report}, ensure_ascii=False, indent=2))
        return 1 if report["bypasses"] else 0
    problems = check()
    print(json.dumps({"status": "FAIL" if problems else "PASS", "problems": problems}, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
