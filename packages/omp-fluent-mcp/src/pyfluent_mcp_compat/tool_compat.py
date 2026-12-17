"""Compatibility report tool — environment and profile discovery."""
from __future__ import annotations

from typing import Any

from .discovery import discover_environment as _discover_environment
from .error_receipt import error_envelope, recovery_directive
from ._helpers import profile_manifest_path, resolve_ansys_root


def _discover_shim(**kwargs):
    from .tools import discover_environment
    return discover_environment(**kwargs)


def _generated_root_shim():
    from .tools import _generated_root
    return _generated_root()


async def compatibility_report_tool(
    backend: Any,
    *,
    ansys_root: str = "",
    legacy_verified: bool = False,
) -> dict[str, object]:
    del backend
    manifest_path = profile_manifest_path()
    root, root_error = resolve_ansys_root(ansys_root, profile_manifest=manifest_path)
    if root_error is not None:
        return root_error
    try:
        gen_root = _generated_root_shim()
    except FileNotFoundError as exc:
        return error_envelope(
            error_code="generated-root-not-found",
            message=str(exc),
            error_class="configuration",
            recovery=recovery_directive(
                "fix_arguments",
                hint="set PYFLUENT_CODEGEN_OUTDIR or expose the generated tree on sys.path",
            ),
        )
    report = _discover_shim(
        ansys_root=root,
        generated_root=gen_root,
        legacy_verified=legacy_verified,
        profile_manifest=manifest_path,
    )
    return {"status": "ok", **report.to_dict()}
