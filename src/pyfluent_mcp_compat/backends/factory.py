"""Backend factory preventing silent fallback to FakeFluentBackend in production."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .fake_fluent import FakeFluentBackend
from .protocol import FluentBackendProtocol
from .pyfluent_backend import BackendUnavailableError, PyFluentBackend, UnavailableFluentBackend, _has_pyfluent

_VALID_MODES = frozenset({"auto", "pyfluent", "fake"})


def resolve_backend_mode(explicit_mode: str | None = None) -> str:
    raw = (explicit_mode if explicit_mode is not None else os.environ.get("OMP_FLUENT_BACKEND", "auto")).strip().lower()
    if raw not in _VALID_MODES:
        raise ValueError(f"Unsupported backend mode {raw!r}; expected one of {sorted(_VALID_MODES)}")
    return raw


def create_backend(
    mode: str | None = None,
    *,
    work_dir: str | Path | None = None,
    dimension: int = 3,
    precision: str = "double",
    processor_count: int = 2,
    product_version: str = "24.2.0",
    launcher: Any = None,
) -> FluentBackendProtocol:
    """Create a solver backend honoring explicit mode without silent fake fallback.

    - `fake`: explicitly use FakeFluentBackend (offline M0/CI only).
    - `pyfluent`: require live PyFluentBackend (raises BackendUnavailableError if missing).
    - `auto`: return PyFluentBackend when ansys-fluent-core is installed, else UnavailableFluentBackend.
    """
    resolved = resolve_backend_mode(mode)
    if resolved == "fake":
        return FakeFluentBackend()
    if resolved == "pyfluent":
        if launcher is None and not _has_pyfluent():
            raise BackendUnavailableError(
                "fluent_unavailable",
                "OMP_FLUENT_BACKEND=pyfluent requires ansys-fluent-core (`pip install -e .[fluent]`).",
            )
        return PyFluentBackend(
            dimension=dimension,
            precision=precision,
            processor_count=processor_count,
            product_version=product_version,
            work_dir=work_dir,
            launcher=launcher,
        )
    # resolved == "auto"
    if launcher is not None or _has_pyfluent():
        return PyFluentBackend(
            dimension=dimension,
            precision=precision,
            processor_count=processor_count,
            product_version=product_version,
            work_dir=work_dir,
            launcher=launcher,
        )
    return UnavailableFluentBackend()
