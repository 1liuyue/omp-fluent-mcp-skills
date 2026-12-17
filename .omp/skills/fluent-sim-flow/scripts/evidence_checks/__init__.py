"""Compatibility package shim forwarding to ``omp_platform.checks.evidence_checks``."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys

_PKG_SRC = Path(__file__).resolve().parents[5] / "packages" / "omp-fluent-mcp" / "src"
if _PKG_SRC.is_dir() and str(_PKG_SRC) not in sys.path:
    sys.path.insert(0, str(_PKG_SRC))

_MOD = importlib.import_module('omp_platform.checks.evidence_checks')
__path__ = list(_MOD.__path__)
globals().update({k: v for k, v in vars(_MOD).items() if k not in {"__name__", "__file__", "__package__", "__spec__", "__loader__", "__cached__", "__path__"}})
