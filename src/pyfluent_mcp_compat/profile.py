"""Fluent 24.2 SP0 runtime profile generator, verifier, and honest 4-axis compatibility status."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omp_platform.store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _detect_pyfluent_version() -> str:
    try:
        return importlib.metadata.version("ansys-fluent-core")
    except importlib.metadata.PackageNotFoundError:
        return "unavailable"


def _hash_string(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def generate_profile(
    output_dir: str | Path,
    *,
    ansys_root: str | Path | None = None,
    expected_tools_path: str | Path | None = None,
    build_id: str | None = None,
) -> dict[str, Any]:
    """Generate a host-local `profile-lock.json` for Fluent 24.2 SP0 with honest 4-axis reporting."""
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    root_str = str(ansys_root) if ansys_root else os.environ.get("AWP_ROOT242")
    root_exists = bool(root_str and Path(root_str).is_dir())
    root_digest = _hash_string(str(Path(root_str).resolve()).lower()) if root_exists and root_str else "unavailable"

    pyfluent_ver = _detect_pyfluent_version()
    expected_tools_sha = "unavailable"
    if expected_tools_path and Path(expected_tools_path).is_file():
        expected_tools_sha = sha256_file(expected_tools_path)

    runtime_compat = "host-detected-unprobed" if (root_exists and pyfluent_ver != "unavailable") else "offline-only"

    lock_payload: dict[str, Any] = {
        "schema_version": 1,
        "profile_id": "fluent-242-sp0-host",
        "generated_utc": _utc_now(),
        "source": {
            "product_version": "24.2.0",
            "service_pack": 0,
            "build_id": build_id or "unknown",
            "ansys_root_present": root_exists,
            "ansys_root_sha256": root_digest,
        },
        "client": {
            "python": sys.version.split()[0],
            "ansys-fluent-core": pyfluent_ver,
        },
        "compatibility": {
            "official_support": "unsupported-below-sp05",
            "runtime_compatibility": runtime_compat,
            "api_parity": "verified-offline-surface" if expected_tools_sha != "unavailable" else "unknown",
            "mcp_parity": "29-flat-pure-tools",
        },
        "digests": {
            "expected_tools_sha256": expected_tools_sha,
        },
    }

    lock_path = out_dir / "profile-lock.json"
    _atomic_write_json(lock_path, lock_payload)
    return {
        "status": "generated",
        "lock_path": str(lock_path),
        "profile": lock_payload,
    }


def verify_profile(
    lock_path: str | Path,
    *,
    expected_tools_path: str | Path | None = None,
) -> dict[str, Any]:
    """Verify `profile-lock.json` integrity and detect expected-tools hash drift.

    Note: Checks API/tool-surface profile lock hashes only; NEVER blocks on license file HashMismatch.
    """
    path = Path(lock_path).resolve()
    if not path.is_file():
        return {
            "verdict": Verdict.UNKNOWN.value,
            "reason": "profile_lock_missing",
            "lock_path": str(path),
        }

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": f"invalid_json:{exc}",
            "lock_path": str(path),
        }

    if not isinstance(data, dict) or "compatibility" not in data or "digests" not in data:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "missing_required_sections",
            "lock_path": str(path),
        }

    if str(data.get("profile_id", "")).endswith("example-template"):
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "template_lock_cannot_be_used_as_verified_host_profile",
            "lock_path": str(path),
        }

    drift_reasons: list[str] = []
    if expected_tools_path and Path(expected_tools_path).is_file():
        live_sha = sha256_file(expected_tools_path)
        locked_sha = str(data.get("digests", {}).get("expected_tools_sha256", ""))
        if locked_sha != live_sha:
            drift_reasons.append(f"expected_tools_sha256_drift:locked={locked_sha}:live={live_sha}")

    if drift_reasons:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "profile_hash_drift",
            "drift_details": drift_reasons,
            "lock_path": str(path),
        }

    return {
        "verdict": MECHANICAL_MAX_VERDICT.value,
        "reason": "profile_lock_consistent",
        "lock_path": str(path),
        "compatibility": data["compatibility"],
    }


def profile_status(lock_path: str | Path) -> dict[str, Any]:
    """Return concise status of a profile-lock.json file."""
    path = Path(lock_path).resolve()
    if not path.is_file():
        return {"exists": False, "valid": False, "lock_path": str(path), "compatibility": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"exists": True, "valid": False, "error": f"invalid_json:{exc}", "lock_path": str(path)}
    return {
        "exists": True,
        "valid": isinstance(data, dict),
        "lock_path": str(path),
        "profile_id": data.get("profile_id") if isinstance(data, dict) else None,
        "generated_utc": data.get("generated_utc") if isinstance(data, dict) else None,
        "compatibility": data.get("compatibility") if isinstance(data, dict) else None,
        "digests": data.get("digests") if isinstance(data, dict) else None,
    }
