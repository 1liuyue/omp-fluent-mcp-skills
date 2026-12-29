"""Fast targeted test runner: selects only unittest modules affected by local Python edits via AST import graph."""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict, deque
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.check_all import _make_env, offline_env  # noqa: E402


def _module_name(path: Path) -> str | None:
    rel = path.relative_to(ROOT)
    parts = rel.parts
    if not parts or path.suffix != ".py":
        return None
    if parts[0] == "src":
        parts = parts[1:]
    if not parts:
        return None
    mod_parts = list(parts[:-1])
    if path.stem != "__init__":
        mod_parts.append(path.stem)
    return ".".join(mod_parts) if mod_parts else None


def _all_python_files() -> list[Path]:
    files: list[Path] = []
    for base in ("src", "scripts", "demo", "tests"):
        root = ROOT / base
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.py")):
            if "__pycache__" not in p.parts and ".runs" not in p.parts:
                files.append(p)
    return files


def _extract_imports(path: Path, mod: str, known: set[str]) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return set()
    is_pkg = path.stem == "__init__"
    pkg_parts = mod.split(".") if is_pkg else mod.split(".")[:-1]
    deps: set[str] = set()

    def _add_target(name: str) -> None:
        if not name:
            return
        cur = name
        while cur:
            if cur in known:
                deps.add(cur)
                break
            if "." not in cur:
                break
            cur = cur.rsplit(".", 1)[0]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _add_target(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                up = node.level - 1
                base = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
                prefix = ".".join([*base, node.module]) if node.module else ".".join(base)
            else:
                prefix = node.module or ""
            _add_target(prefix)
            for alias in node.names:
                if alias.name != "*":
                    _add_target(f"{prefix}.{alias.name}" if prefix else alias.name)
    return deps


def _changed_files(base_ref: str) -> list[Path]:
    out: set[Path] = set()
    for cmd in (
        ["git", "diff", "--name-only", base_ref],
        ["git", "ls-files", "--others", "--exclude-standard"],
    ):
        proc = subprocess.run(cmd, cwd=ROOT, text=True, encoding="utf-8", errors="replace", capture_output=True)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                p = (ROOT / line.strip()).resolve()
                if p.is_file() and p.suffix == ".py" and p.is_relative_to(ROOT):
                    out.add(p)
    return sorted(out)


def find_affected_tests(changed: list[Path], *, direct: bool = False) -> list[str]:
    all_files = _all_python_files()
    mod_by_path: dict[Path, str] = {}
    for p in all_files:
        name = _module_name(p)
        if name:
            mod_by_path[p.resolve()] = name
    known = set(mod_by_path.values())

    reverse: dict[str, set[str]] = defaultdict(set)
    for p, mod in mod_by_path.items():
        for dep in _extract_imports(p, mod, known):
            reverse[dep].add(mod)

    seeds: set[str] = set()
    for p in changed:
        mod = mod_by_path.get(p.resolve())
        if mod:
            seeds.add(mod)

    visited = set(seeds)
    if direct:
        for seed in list(seeds):
            visited.update(reverse.get(seed, ()))
    else:
        queue: deque[str] = deque(seeds)
        while queue:
            cur = queue.popleft()
            for nxt in reverse.get(cur, ()):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)

    return sorted(m for m in visited if m.startswith("tests.test_") and "." not in m[len("tests."):])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run static checks + only unittest modules affected by changed files.")
    parser.add_argument("--base", default="HEAD", help="Git ref for diff detection (default: HEAD).")
    parser.add_argument("--files", nargs="*", type=Path, default=None, help="Explicit changed Python file paths.")
    parser.add_argument("--list-only", action="store_true", help="Print selected test modules as JSON without running.")
    parser.add_argument("--direct", action="store_true", help="Select only direct 1-hop test importers (fastest).")
    parser.add_argument("--no-static", action="store_true", help="Skip check_all.py --group static.")
    args = parser.parse_args(argv)

    changed = [p.resolve() for p in args.files] if args.files is not None else _changed_files(args.base)
    affected = find_affected_tests(changed, direct=args.direct)

    if args.list_only:
        print(
            json.dumps(
                {
                    "tool": "test_affected.py",
                    "changed_py_files": [p.relative_to(ROOT).as_posix() for p in changed if p.is_relative_to(ROOT)],
                    "affected_test_count": len(affected),
                    "affected_tests": affected,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    started = time.perf_counter()
    if not args.no_static:
        st = subprocess.run([sys.executable, "scripts/check_all.py", "--group", "static"], cwd=ROOT)
        if st.returncode != 0:
            return st.returncode

    if not affected:
        print(json.dumps({"tool": "test_affected.py", "status": "PASS", "affected_test_count": 0}, indent=2))
        return 0

    with tempfile.TemporaryDirectory(prefix="omp-affected-") as tmp:
        isolated_cfg = str(Path(tmp) / "isolated-config.toml")
        env = _make_env(isolated_cfg, skip_demo_subtest=True)
        home = Path(tmp) / "home"
        home.mkdir()
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", *affected],
            cwd=ROOT,
            env=offline_env(env, home),
        )
    elapsed = round(time.perf_counter() - started, 3)
    print(
        json.dumps(
            {
                "tool": "test_affected.py",
                "status": "PASS" if proc.returncode == 0 else "FAIL",
                "affected_test_count": len(affected),
                "duration_s": elapsed,
            },
            indent=2,
        )
    )
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
