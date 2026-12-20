"""Solver and external tool backend adapters."""
from .factory import create_backend, resolve_backend_mode
from .fake_fluent import FakeFluentBackend
from .protocol import FluentBackendProtocol
from .pyfluent_backend import BackendUnavailableError, PyFluentBackend, UnavailableFluentBackend

__all__ = [
    "BackendUnavailableError",
    "FakeFluentBackend",
    "FluentBackendProtocol",
    "PyFluentBackend",
    "UnavailableFluentBackend",
    "create_backend",
    "resolve_backend_mode",
]
