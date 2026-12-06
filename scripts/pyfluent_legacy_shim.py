"""Rebuild the module paths that legacy ansys-fluent-visualization imports.

Principle taken from ``ansys.fluent.core`` itself: its ``__init__`` registers
relocated modules in ``sys.modules`` so old import paths keep resolving, e.g.

    sys.modules["ansys.fluent.core.exceptions"] = diagnostics.exceptions
    sys.modules["ansys.fluent.core.fluent_connection"] = connectivity.fluent_connection

That covers pure moves. Core deliberately registers nothing for ``fields/``,
because 0.43 changed the layout rather than the location, so core 0.41/0.42
consumers still fail there. This module closes that gap from outside the
installed package: module identity for moves, symbol stubs for layout changes,
always delegating to the modern module instead of copying its code.

    import pyfluent_legacy_shim
    pyfluent_legacy_shim.install()          # before importing the legacy consumer
    from ansys.fluent.visualization import Contour

Nothing is written to the installed packages and no version is checked; the shim
only registers module objects in this process. If a future core moves a target
again, ``install()`` raises with the missing names instead of failing later.
"""

from __future__ import annotations

import importlib
import sys
import types

#: Legacy path -> (modern module, names the legacy consumer imports).
#:
#: Identity aliasing (``sys.modules[old] = new``) is only correct when the modern
#: module exposes every name the old path exposed. All four paths below fail that
#: test - they either moved symbols inwards or dropped ``_to_field_name_str`` - so
#: each gets an explicit stub that forwards anything else to the modern module.
_FIELD_DATA_INTERFACE_NAMES = (
    "ScalarFieldDataRequest",
    "SurfaceFieldDataRequest",
    "VectorFieldDataRequest",
    "PathlinesFieldDataRequest",
    "SurfaceDataType",
    "_to_field_name_str",
)

REBUILT = {
    "ansys.fluent.core.field_data_interfaces": (
        "ansys.fluent.core.fields.field_data",
        _FIELD_DATA_INTERFACE_NAMES,
    ),
    "ansys.fluent.core.fields.field_data_interfaces": (
        "ansys.fluent.core.fields.field_data",
        _FIELD_DATA_INTERFACE_NAMES,
    ),
    "ansys.fluent.core.fields.live_field_data": (
        "ansys.fluent.core.fields.field_data",
        ("_to_field_name_str", "LiveFieldData"),
    ),
    "ansys.fluent.core.utils.context_managers": (
        "ansys.fluent.core.execution",
        ("_get_active_session",),
    ),
}


def _naming_strategy():
    from ansys.fluent.core._variable_strategies.field import FluentFieldDataNamingStrategy

    return FluentFieldDataNamingStrategy()


def _stub(old: str, modern: str, names: tuple[str, ...]) -> types.ModuleType:
    target = importlib.import_module(modern)
    missing = [name for name in names if not hasattr(target, name) and name != "_to_field_name_str"]
    if missing:
        raise RuntimeError(f"{modern} no longer exposes {missing}; update the shim")

    module = types.ModuleType(old)
    module.__doc__ = f"Compatibility view of {modern}, registered by pyfluent_legacy_shim."
    for name in names:
        if name == "_to_field_name_str":
            strategy = _naming_strategy()
            setattr(module, name, strategy.to_string)
        else:
            setattr(module, name, getattr(target, name))

    def __getattr__(attribute: str):
        return getattr(target, attribute)

    module.__getattr__ = __getattr__
    return module


def install() -> dict:
    """Register the legacy paths. Idempotent; returns what each path resolved to."""
    report: dict[str, str] = {}
    for old, (modern, names) in REBUILT.items():
        existing = sys.modules.get(old)
        if isinstance(existing, types.ModuleType) and getattr(existing, "__doc__", "").startswith(
            "Compatibility view of"
        ):
            report[old] = f"already {modern}"
            continue
        sys.modules[old] = _stub(old, modern, names)
        report[old] = f"{modern} via stub"
    return report


def verify() -> dict:
    """Import every rewritten path and report the symbols the consumer needs."""
    results = {}
    for old in REBUILT:
        try:
            module = importlib.import_module(old)
        except Exception as exc:  # noqa: BLE001 - reported, never hidden
            results[old] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            continue
        symbols = REBUILT[old][1]
        results[old] = {
            "ok": True,
            "module": getattr(module, "__name__", "?"),
            "symbols": {name: hasattr(module, name) for name in symbols},
        }
    return results


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Legacy pyfluent import shim.")
    parser.add_argument("--check", action="store_true", help="install, then verify every path")
    parser.add_argument(
        "--import",
        dest="target",
        default=None,
        help="after installing, import this module and report its file",
    )
    args = parser.parse_args(argv)

    report = install()
    payload = {"installed": report}
    if args.check:
        payload["verified"] = verify()
    if args.target:
        module = importlib.import_module(args.target)
        payload["imported"] = {"module": args.target, "file": getattr(module, "__file__", None)}
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
