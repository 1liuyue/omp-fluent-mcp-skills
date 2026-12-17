"""Compatibility package shim forwarding to ``omp_platform.render._figkit``."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys

_PKG_SRC = Path(__file__).resolve().parents[2] / "packages" / "omp-fluent-mcp" / "src"
if _PKG_SRC.is_dir() and str(_PKG_SRC) not in sys.path:
    sys.path.insert(0, str(_PKG_SRC))

_MOD = importlib.import_module('omp_platform.render._figkit')
__path__ = list(_MOD.__path__)
globals().update({k: v for k, v in vars(_MOD).items() if k not in {"__name__", "__file__", "__package__", "__spec__", "__loader__", "__cached__", "__path__"}})
