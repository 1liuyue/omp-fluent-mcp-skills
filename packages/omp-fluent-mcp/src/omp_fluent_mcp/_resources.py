"""Package-relative resource helpers for ``omp-fluent-mcp``.

All packaged data files, contract Markdown docs, and bundled render scripts are
resolved relative to the installed ``omp_platform`` package so the MCP server
never depends on a source repository checkout or ``Path(__file__).parents[N]``.
"""
from __future__ import annotations

from importlib import resources
from pathlib import Path


def _package_dir(package_name: str) -> Path:
    return Path(str(resources.files(package_name)))


def data_dir() -> Path:
    """Return the installed ``omp_platform/data`` directory."""
    return _package_dir("omp_platform.data")


def data_file(name: str) -> Path:
    """Return a file inside ``omp_platform/data`` (e.g. ``pitfalls.json``)."""
    return data_dir() / name


def contracts_dir() -> Path:
    """Return the installed ``omp_platform/data/contracts`` directory."""
    return data_dir() / "contracts"


def contract_file(name: str) -> Path:
    """Return a contract Markdown file (e.g. ``gates.md``, ``modes.md``, ``steps.md``)."""
    return contracts_dir() / name


def checks_dir() -> Path:
    """Return the installed ``omp_platform/checks`` directory."""
    return _package_dir("omp_platform.checks")


def render_dir() -> Path:
    """Return the installed ``omp_platform/render`` directory."""
    return _package_dir("omp_platform.render")


def render_script(name: str) -> Path:
    """Return a bundled render script path inside ``omp_platform/render``."""
    return render_dir() / name


__all__ = [
    "checks_dir",
    "contract_file",
    "contracts_dir",
    "data_dir",
    "data_file",
    "render_dir",
    "render_script",
]
