"""Public package facade for ``omp-fluent-mcp``."""
from __future__ import annotations

from importlib import metadata

try:
    __version__ = metadata.version("omp-fluent-mcp")
except metadata.PackageNotFoundError:
    __version__ = "0.3.0.dev0"

__all__ = ["__version__"]
