"""Shared helpers for companion tool modules.

Contains path/profile helpers and busy-state payload builders used across
compatibility, compare, surface and flux tools. Kept separate so each tool
module imports only what it needs.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from .error_receipt import error_envelope, recovery_directive

_BUSY_NEXT = "call session_status and wait until state=finished; do not retry yet"


def path_probe_error(exc: BaseException) -> dict[str, Any]:
    """Structured fallback when probing one solver settings/field path raises."""
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "error_code": "path_probe_failed",
        "error_class": "probe",
        "exists": None,
        "is_active": None,
    }


def busy_payload(message: str) -> dict[str, Any]:
    return error_envelope(
        error_code="operation_in_progress",
        message=message,
        error_class="busy",
        recovery=recovery_directive("wait", hint=_BUSY_NEXT),
        next_step=_BUSY_NEXT,
    )


def busy_from_exception(exc: BaseException) -> dict[str, Any] | None:
    if getattr(exc, "error_code", None) != "operation_in_progress":
        return None
    return busy_payload(getattr(exc, "message", None) or str(exc))


def busy_from_result(result: Any) -> dict[str, Any] | None:
    if getattr(result, "error_code", None) != "operation_in_progress":
        return None
    return busy_payload(getattr(result, "message", None) or "a solver call is still running")


def root_key(value: object) -> str:
    """Normalise an install root for comparison.

    Windows paths are case-insensitive and may mix ``/`` and ``\\``; the key
    folds case and separators textually so comparison never touches the
    filesystem and works the same on any host.
    """
    text = str(value).strip().strip('"').replace("\\", "/")
    # Collapse redundant separators without touching the filesystem or HOME.
    while "//" in text:
        text = text.replace("//", "/")
    return text.rstrip("/").casefold()


def profile_manifest_path() -> Path | None:
    raw = os.environ.get("OMP_PYFLUENT_PROFILE_MANIFEST", "").strip().strip('"')
    return Path(raw) if raw else None


def profile_manifest_root(
    manifest_path: Path,
) -> tuple[Path | None, dict[str, object] | None]:
    """Return the profile-bound install root from ``manifest["source"]["ansys_root"]``.

    A missing, unreadable or root-less manifest is a structured profile
    configuration error: the report is never generated against a root the
    profile does not bind.
    """
    next_step = (
        "point OMP_PYFLUENT_PROFILE_MANIFEST at an existing profile manifest, "
        "or drop it and pass an explicit ansys_root"
    )

    def _profile_error(message: str, **projection: Any) -> dict[str, Any]:
        return error_envelope(
            error_code="profile_configuration_error",
            message=message,
            error_class="configuration",
            recovery=recovery_directive("fix_arguments", hint=next_step),
            profile_manifest=str(manifest_path),
            next_step=next_step,
            **projection,
        )

    if not manifest_path.is_file():
        return None, _profile_error(
            f"configured profile manifest does not exist: {manifest_path}",
            reason="manifest-missing",
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return None, _profile_error(
            "configured profile manifest is not readable JSON: "
            f"{type(exc).__name__}: {exc}",
            reason="manifest-unreadable",
        )
    source = manifest.get("source") if isinstance(manifest, dict) else None
    raw = source.get("ansys_root") if isinstance(source, dict) else None
    if not isinstance(raw, str) or not raw.strip().strip('"'):
        return None, _profile_error(
            "configured profile manifest has no source.ansys_root to bind the install root",
            reason="manifest-missing-ansys-root",
        )
    return Path(raw.strip().strip('"')).expanduser(), None


_AWP_ROOT_NAME = re.compile(r"AWP_ROOT\d*")


def resolve_ansys_root(
    ansys_root: str,
    *,
    profile_manifest: Path | None,
) -> tuple[Path | None, dict[str, object] | None]:
    """Resolve the one install root the compatibility report may describe.

    The report and the configured profile must resolve to the same install:
    an explicit ``ansys_root`` wins only when it matches the manifest's
    ``source.ansys_root`` after normalisation; without an explicit root a
    configured profile binds the root; without a profile exactly one valid
    ``AWP_ROOT*`` may default and several are fail-closed.
    """
    manifest_root: Path | None = None
    if profile_manifest is not None:
        manifest_root, error = profile_manifest_root(profile_manifest)
        if error is not None:
            return None, error

    explicit = str(ansys_root).strip().strip('"')
    if explicit:
        root = Path(explicit).expanduser()
        if manifest_root is not None and root_key(root) != root_key(manifest_root):
            next_step = (
                "drop ansys_root to report on the profile install, or point "
                "OMP_PYFLUENT_PROFILE_MANIFEST at the profile matching this install"
            )
            return None, error_envelope(
                error_code="ansys-root-profile-mismatch",
                message=(
                    "the explicit ansys_root resolves to a different install than the "
                    "configured profile manifest source.ansys_root"
                ),
                error_class="configuration",
                recovery=recovery_directive("fix_arguments", hint=next_step),
                ansys_root=str(root),
                profile_ansys_root=str(manifest_root),
                profile_manifest=str(profile_manifest),
                next_step=next_step,
            )
        return root, None
    if manifest_root is not None:
        return manifest_root, None

    candidates = sorted(
        (
            (name, value.strip().strip('"'))
            for name, value in os.environ.items()
            if _AWP_ROOT_NAME.fullmatch(name) and value.strip().strip('"')
        ),
    )
    if len(candidates) == 1:
        return Path(candidates[0][1]), None
    if not candidates:
        return None, error_envelope(
            error_code="ansys-root-not-found",
            message="Pass ansys_root or configure an AWP_ROOTnnn environment variable.",
            error_class="configuration",
            recovery=recovery_directive("fix_arguments"),
        )
    next_step = (
        "pass ansys_root explicitly, or bind a profile via "
        "OMP_PYFLUENT_PROFILE_MANIFEST, or remove the extra AWP_ROOTnnn variables"
    )
    return None, error_envelope(
        error_code="ambiguous-ansys-root",
        message=(
            "more than one AWP_ROOTnnn environment variable is configured and no "
            "profile is bound; refusing to guess which install to report on"
        ),
        error_class="configuration",
        recovery=recovery_directive("fix_arguments", hint=next_step),
        candidates=[{"name": name, "value": value} for name, value in candidates],
        next_step=next_step,
    )


def generated_root() -> Path:
    external = os.getenv("PYFLUENT_CODEGEN_OUTDIR", "").strip().strip('"')
    if external:
        path = Path(external)
        if not path.is_dir():
            raise FileNotFoundError(f"configured PYFLUENT_CODEGEN_OUTDIR does not exist: {path}")
        return path
    # Resolve from sys.path without importing ansys.fluent.core, whose import
    # chain reads the user home directory (may be unset in tests/sandboxes).
    for entry in sys.path:
        candidate = Path(entry) / "ansys" / "fluent" / "core" / "generated"
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("cannot locate ansys.fluent.core generated tree on sys.path")
