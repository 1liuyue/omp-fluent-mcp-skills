"""Lightweight zero-Fluent MCP server (``omp-cfd-toolkit-mcp``).

Imports ONLY ``fastmcp`` and offline ``omp_platform`` / adapter kernels —
ZERO ``ansys-fluent-mcp`` or ``ansys-fluent-core`` imports — for sub-second
startup in pure offline preflight, mesh/DPF/figure audit, and publication
rendering workflows.

The exposed tool list is not hand-maintained: :data:`TOOLKIT_EXPOSED` is read
from the pure-metadata :mod:`._tool_catalog`, and every registered tool is
derived from :func:`pyfluent_mcp_compat.tool_registry.toolkit_specs`. Parameter
semantics, descriptions, annotations and connection requirements come from that
single binding view; this module only adapts them to FastMCP's transport.
"""
from __future__ import annotations

import argparse
import inspect
import json
from pathlib import Path
from typing import Any, get_type_hints

from fastmcp import FastMCP

from .sop_tools import ensure_workspace_on_path

ensure_workspace_on_path()
from ._worker_pool import get_worker_pool  # noqa: E402
from .error_receipt import guard_errors  # noqa: E402
from .tool_registry import (  # noqa: E402
    TOOLKIT_ROUTE,
    InvocationMode,
    ToolSpecEntry,
    toolkit_exposed_names,
    toolkit_specs,
    with_tool_identity,
)

from omp_fluent_mcp._resources import data_file as _omp_data_file

_PITFALLS_JSON = _omp_data_file("pitfalls.json")

#: Names this zero-Fluent server must expose, derived from the tool catalog.
TOOLKIT_EXPOSED: frozenset[str] = toolkit_exposed_names()


def _toolkit_callable(spec: ToolSpecEntry):
    """Build one wire callable from the canonical handler and its signature.

    No parameter is redeclared here: the canonical signature (minus an injected
    backend) becomes the FastMCP schema, and a thin closure supplies the
    transport-specific ``None`` backend for backend-injected handlers.
    """
    if spec.handler is None:
        raise LookupError(f"tool {spec.name!r}: toolkit binding has no callable")
    handler = with_tool_identity(
        guard_errors(spec.handler), tool=spec.name, route=TOOLKIT_ROUTE
    )
    canonical = handler
    while getattr(canonical, "__wrapped__", None) is not None:
        canonical = canonical.__wrapped__
    try:
        hints = get_type_hints(canonical, include_extras=True)
    except Exception as exc:  # noqa: BLE001 - fail closed with the owning tool
        raise ValueError(
            f"tool {spec.name!r}: cannot resolve canonical annotations: {exc}"
        ) from exc

    signature = inspect.signature(handler)
    params = [
        param.replace(annotation=hints.get(param.name, param.annotation))
        for param in signature.parameters.values()
        if not (
            param.name == "backend"
            and spec.invocation_mode is InvocationMode.BACKEND_INJECTED
        )
    ]
    return_annotation = hints.get("return", signature.return_annotation)
    public_signature = inspect.Signature(params, return_annotation=return_annotation)

    is_async = inspect.iscoroutinefunction(handler)
    if spec.invocation_mode is InvocationMode.BACKEND_INJECTED:
        if is_async:

            async def bound(**kwargs: Any) -> Any:
                return await handler(None, **kwargs)

        else:

            def bound(**kwargs: Any) -> Any:  # type: ignore[no-redef]
                return handler(None, **kwargs)

    elif is_async:

        async def bound(**kwargs: Any) -> Any:  # type: ignore[no-redef]
            return await handler(**kwargs)

    else:

        def bound(**kwargs: Any) -> Any:  # type: ignore[no-redef]
            return handler(**kwargs)

    bound.__name__ = spec.name
    bound.__qualname__ = f"toolkit.{spec.name}"
    bound.__doc__ = getattr(canonical, "__doc__", None)
    bound.__signature__ = public_signature  # type: ignore[attr-defined]
    bound.__annotations__ = {param.name: param.annotation for param in params}
    if return_annotation is not inspect.Signature.empty:
        bound.__annotations__["return"] = return_annotation
    return bound


def _toolkit_tool(
    mcp: FastMCP,
    name: str,
    registered: set[str],
    specs: dict[str, ToolSpecEntry] | None = None,
):
    """Register one toolkit tool, refusing uncatalogued or duplicate names."""
    if name not in TOOLKIT_EXPOSED:
        raise RuntimeError(f"tool {name!r} is not catalogued as toolkit-exposed")
    if name in registered:
        raise RuntimeError(f"tool {name!r}: duplicate toolkit registration")
    if specs is None:
        specs = {spec.name: spec for spec in toolkit_specs(TOOLKIT_EXPOSED)}
    spec = specs.get(name)
    if spec is None:
        raise LookupError(f"tool {name!r}: toolkit binding is missing")
    registered.add(name)
    return mcp.tool(
        name=spec.name,
        description=spec.description,
        annotations=spec.annotation_profile,
    )(_toolkit_callable(spec))


def create_toolkit_server() -> FastMCP:
    derived = toolkit_exposed_names()
    missing = sorted(derived - TOOLKIT_EXPOSED)
    if missing:
        raise RuntimeError(
            f"tool {missing[0]!r}: catalogued toolkit tool is missing from registration"
        )
    # Resolve and validate every binding before registering any tool.
    specs = {spec.name: spec for spec in toolkit_specs(TOOLKIT_EXPOSED)}
    mcp = FastMCP(
        name="omp-cfd-toolkit",
        instructions=(
            "Zero-Fluent offline CFD engineering toolkit: L0-L4b SOP preflight & audits, "
            "HDF5 mesh audit, offline DPF probe, 3D/2D publication figure pipeline, and "
            "self-evolving pitfalls catalog."
        ),
    )
    _registered: set[str] = set()
    for name in specs:
        _toolkit_tool(mcp, name, _registered, specs)

    @mcp.resource("cfd://pitfalls/catalog", mime_type="application/json")
    def pitfalls_catalog_resource() -> str:
        """Read-only JSON catalog of known CFD & Fluent pitfalls."""
        if _PITFALLS_JSON.is_file():
            return _PITFALLS_JSON.read_text(encoding="utf-8")
        return json.dumps({"pitfalls": [], "note": "catalog not found"})

    @mcp.resource("cfd://worker-pool/stats", mime_type="application/json")
    def worker_pool_stats_resource() -> str:
        """Live status of the persistent warm worker pool (PyVista/Matplotlib/DPF)."""
        return json.dumps(get_worker_pool().stats(), indent=2)

    if _registered != TOOLKIT_EXPOSED:
        raise RuntimeError(
            "toolkit exposure drifted from _tool_catalog: "
            f"missing={sorted(TOOLKIT_EXPOSED - _registered)} "
            f"unexpected={sorted(_registered - TOOLKIT_EXPOSED)}"
        )
    return mcp


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omp-cfd-toolkit-mcp")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    return parser


def launcher(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    server = create_toolkit_server()
    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(transport="http", host=args.host, port=args.port)


if __name__ == "__main__":
    launcher()
