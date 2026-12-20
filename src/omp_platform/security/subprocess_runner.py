"""Minimal subprocess environment builder and stdlib AST snippet validator."""
from __future__ import annotations

import ast
import os
from typing import Mapping

_SAFE_ENV_KEYS = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "COMSPEC",
        "TEMP",
        "TMP",
        "WINDIR",
        "PATHEXT",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "LANG",
        "LC_ALL",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "PYVISTA_OFF_SCREEN",
        "AWP_ROOT242",
    }
)

_FORBIDDEN_MODULES = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "shutil",
        "socket",
        "urllib",
        "http",
        "ftplib",
        "requests",
        "httpx",
        "ctypes",
        "importlib",
        "pathlib",
        "pickle",
        "marshal",
    }
)

_FORBIDDEN_CALLS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "input",
        "breakpoint",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "type",
        "dir",
        "memoryview",
    }
)


class AstSecurityError(ValueError):
    """Raised when a code snippet violates the AST allowlist."""


def build_minimal_env(
    *,
    base_env: Mapping[str, str] | None = None,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return a sanitized minimal subprocess environment stripping keys, tokens, and proxies."""
    source = base_env if base_env is not None else os.environ
    clean: dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if upper in _SAFE_ENV_KEYS:
            clean[key] = value
    clean.setdefault("PYTHONUTF8", "1")
    clean.setdefault("NO_PROXY", "*")
    if extra:
        for k, v in extra.items():
            clean[str(k)] = str(v)
    return clean


def validate_ast_snippet(source: str) -> None:
    """Validate that a Python snippet contains no forbidden imports, builtins, or dunder escapes."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise AstSecurityError(f"Syntax error in snippet: {exc}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _FORBIDDEN_MODULES:
                    raise AstSecurityError(f"Forbidden import: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".", 1)[0]
            if mod in _FORBIDDEN_MODULES:
                raise AstSecurityError(f"Forbidden import from: {node.module}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALLS:
                raise AstSecurityError(f"Forbidden builtin call: {node.func.id}()")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__") and node.attr.endswith("__"):
            raise AstSecurityError(f"Forbidden dunder attribute access: {node.attr}")
        elif isinstance(node, ast.Name) and node.id.startswith("__") and node.id.endswith("__"):
            raise AstSecurityError(f"Forbidden dunder identifier access: {node.id}")
