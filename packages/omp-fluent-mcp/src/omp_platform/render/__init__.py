"""Bundled offline Fluent rendering workers and publication figure tools."""
from __future__ import annotations

import sys
from pathlib import Path

_RENDER_DIR = str(Path(__file__).resolve().parent)
if _RENDER_DIR not in sys.path:
    sys.path.append(_RENDER_DIR)
