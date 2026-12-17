"""Bundled Fluent evidence checks, gate contract parser, and run validators."""
from __future__ import annotations

import sys
from pathlib import Path

_CHECKS_DIR = str(Path(__file__).resolve().parent)
if _CHECKS_DIR not in sys.path:
    sys.path.append(_CHECKS_DIR)

