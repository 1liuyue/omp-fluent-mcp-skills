"""Implementation of ``omp-fluent setup``, ``doctor``, and ``mcp-config``."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import sys
from typing import Any

from . import __version__
from .config import (
    DEFAULT_DISTRIBUTED_POLICY,
    DEFAULT_DISTRIBUTED_TOOL_PROFILE,
    OmpFluentConfig,
    SUPPORTED_ANSYS_VERSION,
    VALID_POLICIES,
    VALID_TOOL_PROFILES,
    default_config_path,
    default_profile_dir,
    default_workspace_root,
    detect_ansys_v242,
    load_config,
    profile_environment,
    save_config,
    validate_v242_version,
)


def _find_script_executable(name: str) -> str:
    """Resolve the absolute path of an installed console script in the current venv."""
    exe_dir = Path(sys.executable).resolve().parent
    candidates = [exe_dir / f"{name}.exe", exe_dir / name] if sys.platform == "win32" else [exe_dir / name]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return str(Path(sys.executable).resolve())


_CLEAR_ALIASES = {
    "license": "license_file",
    "license-file": "license_file",
    "dpf-python": "dpf_python",
    "workbench-python": "workbench_python",
    "pvpython": "pvpython",
    "profile-manifest": "profile_manifest",
}
_CLEARABLE_FIELDS = frozenset(_CLEAR_ALIASES.values())
_CONFIG_FIELDS = (
    "ansys_root",
    "license_file",
    "profile_dir",
    "profile_manifest",
    "workspace_root",
    "policy_mode",
    "tool_profile",
    "dpf_python",
    "workbench_python",
    "pvpython",
)


def _normalize_clear(clear_fields: Any) -> set[str]:
    if clear_fields is None:
        return set()
    if isinstance(clear_fields, str):
        items = [clear_fields]
    elif isinstance(clear_fields, (list, tuple, set)):
        items = list(clear_fields)
    else:
        raise ValueError("clear_fields must be a list of field names")
    resolved: set[str] = set()
    for item in items:
        raw = str(item).strip()
        mapped = _CLEAR_ALIASES.get(raw, raw)
        if mapped not in _CLEARABLE_FIELDS:
            raise ValueError(
                f"unknown clear field {item!r}; expected one of {sorted(_CLEAR_ALIASES)}"
            )
        resolved.add(mapped)
    return resolved


def _config_diff(existing: OmpFluentConfig | None, cfg: OmpFluentConfig) -> dict[str, dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    for field in _CONFIG_FIELDS:
        old = getattr(existing, field) if existing is not None else None
        new = getattr(cfg, field)
        if old == new:
            continue
        if field == "license_file":
            old, new = ("<redacted>" if old else ""), ("<redacted>" if new else "")
        changes[field] = {"old": old, "new": new}
    return changes


def run_setup(
    *,
    ansys_root: str | None = None,
    workspace: str | None = None,
    profile_dir: str | None = None,
    license_file: str | None = None,
    policy: str | None = None,
    tool_profile: str | None = None,
    dpf_python: str | None = None,
    workbench_python: str | None = None,
    pvpython: str | None = None,
    clear_fields: Any = None,
    reset: bool = False,
    dry_run: bool = False,
    config_path: Path | None = None,
    allow_missing_ansys: bool = False,
) -> dict[str, Any]:
    """Discover local Ansys v242 environment and merge machine-local ``config.toml``.

    Omitted arguments preserve the existing configuration; only explicitly passed
    fields are changed. ``clear_fields`` empties selected optional references,
    ``reset`` rebuilds from defaults, and ``dry_run`` reports a redacted diff
    without creating directories or writing files.
    """
    target_path = (
        config_path.expanduser() if config_path is not None else default_config_path()
    )
    existing: OmpFluentConfig | None = None
    if not reset and target_path.is_file():
        existing = load_config(target_path)

    clear = _normalize_clear(clear_fields)
    explicit: dict[str, str | None] = {
        "license_file": license_file,
        "dpf_python": dpf_python,
        "workbench_python": workbench_python,
        "pvpython": pvpython,
    }
    for field, value in explicit.items():
        if field in clear and value is not None:
            raise ValueError(f"cannot both set and clear {field}")

    resolved_policy = (
        policy
        if policy is not None
        else (existing.policy_mode if existing is not None else DEFAULT_DISTRIBUTED_POLICY)
    )
    if resolved_policy not in VALID_POLICIES:
        raise ValueError(f"invalid policy {resolved_policy!r}; expected {sorted(VALID_POLICIES)}")
    resolved_tool_profile = (
        tool_profile
        if tool_profile is not None
        else (
            existing.tool_profile
            if existing is not None
            else DEFAULT_DISTRIBUTED_TOOL_PROFILE
        )
    )
    if resolved_tool_profile not in VALID_TOOL_PROFILES:
        raise ValueError(
            f"invalid tool_profile {resolved_tool_profile!r}; expected {sorted(VALID_TOOL_PROFILES)}"
        )

    if ansys_root is not None:
        detected_root, source = detect_ansys_v242(ansys_root)
    elif existing is not None and existing.ansys_root:
        detected_root, source = detect_ansys_v242(existing.ansys_root)
        if detected_root is not None:
            source = "config:preserved"
    else:
        detected_root, source = detect_ansys_v242(None)
    if detected_root is None and not allow_missing_ansys:
        return {
            "status": "FAIL",
            "error": source,
            "hint": "Install Ansys 2024 R2 (v242), set AWP_ROOT242, or pass --ansys-root <path-to-v242>.",
        }

    runtime_info: dict[str, Any] = {}
    if detected_root is not None:
        ok, ver_msg = validate_v242_version(detected_root)
        if not ok:
            return {"status": "FAIL", "error": ver_msg}
        from pyfluent_mcp_compat.profile import runtime_facts

        runtime_info = dict(runtime_facts(detected_root))

    if profile_dir is not None:
        profile_source = profile_dir
    elif existing is not None and existing.profile_dir:
        profile_source = existing.profile_dir
    elif config_path is not None:
        profile_source = str(config_path.expanduser().resolve().parent / "profiles" / "v242")
    else:
        profile_source = str(default_profile_dir())
    prof_dir = Path(profile_source).expanduser().resolve()
    manifest_path = prof_dir / "profile-manifest.json"
    profile_dir_changed = (
        existing is not None
        and existing.profile_dir
        and Path(existing.profile_dir).expanduser().resolve() != prof_dir
    )
    if "profile_manifest" in clear:
        manifest_value = ""
    elif existing is not None and existing.profile_manifest and not profile_dir_changed:
        manifest_value = existing.profile_manifest
    else:
        manifest_value = str(manifest_path) if manifest_path.is_file() else ""

    if workspace is not None:
        ws_root = Path(workspace).expanduser().resolve()
    elif existing is not None and existing.workspace_root:
        ws_root = Path(existing.workspace_root).expanduser().resolve()
    else:
        ws_root = default_workspace_root()

    license_value = (
        ""
        if "license_file" in clear
        else (
            license_file
            if license_file is not None
            else (existing.license_file if existing is not None else "")
        )
    )
    dpf_value = (
        ""
        if "dpf_python" in clear
        else (
            dpf_python
            if dpf_python is not None
            else (existing.dpf_python if existing is not None else "")
        )
    )
    workbench_value = (
        ""
        if "workbench_python" in clear
        else (
            workbench_python
            if workbench_python is not None
            else (existing.workbench_python if existing is not None else "")
        )
    )
    pvpython_value = (
        ""
        if "pvpython" in clear
        else (
            pvpython
            if pvpython is not None
            else (existing.pvpython if existing is not None else "")
        )
    )

    cfg = OmpFluentConfig(
        ansys_version=existing.ansys_version if existing is not None else SUPPORTED_ANSYS_VERSION,
        ansys_root=str(detected_root) if detected_root is not None else "",
        license_file=str(license_value),
        profile_dir=str(prof_dir),
        profile_manifest=manifest_value,
        workspace_root=str(ws_root),
        policy_mode=resolved_policy,
        tool_profile=resolved_tool_profile,
        dpf_python=str(dpf_value),
        workbench_python=str(workbench_value),
        pvpython=str(pvpython_value),
    )
    changes = _config_diff(existing, cfg)
    report: dict[str, Any] = {
        "status": "OK" if detected_root is not None else "DEGRADED",
        "config_path": str(target_path),
        "ansys_root": cfg.ansys_root,
        "ansys_source": source,
        "runtime": runtime_info,
        "profile_dir": cfg.profile_dir,
        "profile_manifest_present": manifest_path.is_file(),
        "workspace_root": cfg.workspace_root,
        "policy_mode": cfg.policy_mode,
        "tool_profile": cfg.tool_profile,
        "dry_run": bool(dry_run),
        "changed": bool(changes) or existing is None,
        "changes": changes,
        "next_steps": [
            "omp-fluent doctor",
            "omp-fluent mcp-config --client antigravity",
        ],
    }
    if dry_run:
        return report

    prof_dir.mkdir(parents=True, exist_ok=True)
    ws_root.mkdir(parents=True, exist_ok=True)
    saved = save_config(cfg, config_path)
    report["config_path"] = str(saved)
    return report


def _check_optional_module(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except Exception:
        return False


def run_doctor(*, config_path: Path | None = None, target="live", handshake=False, server="pyfluent-compat") -> dict[str, Any]:
    """Diagnose local Ansys v242, license, profile, workspace, and optional extras."""
    cfg_path = config_path or default_config_path()
    checks: list[dict[str, Any]] = []

    cfg: OmpFluentConfig | None = None
    if cfg_path.is_file():
        try:
            cfg = load_config(cfg_path)
            checks.append({"name": "config", "status": "OK", "path": str(cfg_path)})
        except Exception as exc:
            checks.append({"name": "config", "status": "FAIL", "path": str(cfg_path), "detail": str(exc)})
    else:
        checks.append({
            "name": "config",
            "status": "DEGRADED",
            "path": str(cfg_path),
            "detail": "config.toml not found; run 'omp-fluent setup' first",
        })

    # 1. Ansys v242 check
    explicit_root = cfg.ansys_root if (cfg and cfg.ansys_root) else None
    ansys_root, source = detect_ansys_v242(explicit_root)
    runtime_info: dict[str, Any] = {}
    if ansys_root is not None:
        ok, ver_msg = validate_v242_version(ansys_root)
        from pyfluent_mcp_compat.profile import package_versions, runtime_facts

        runtime_info = dict(runtime_facts(ansys_root))
        pkgs = package_versions()
        checks.append({
            "name": "ansys_v242",
            "status": "OK" if ok else "FAIL",
            "root": str(ansys_root),
            "source": source,
            "runtime": runtime_info,
            "packages": pkgs,
            "detail": ver_msg,
        })
    else:
        checks.append({
            "name": "ansys_v242",
            "status": "FAIL",
            "detail": source,
            "hint": "Install Ansys 2024 R2 (v242) or set AWP_ROOT242.",
        })

    # 2. License env check (degraded, not fatal: offline tools work without license)
    lic = (cfg.license_file if cfg else "") or os.environ.get("ANSYSLMD_LICENSE_FILE", "").strip()
    if lic:
        checks.append({"name": "license_env", "status": "OK", "configured": True})
    else:
        checks.append({
            "name": "license_env",
            "status": "DEGRADED",
            "configured": False,
            "detail": "ANSYSLMD_LICENSE_FILE not set; offline tools still work, live Fluent solve requires license",
        })

    # 3. Runtime profile check
    manifest_raw = (
        (cfg.profile_manifest if cfg else "")
        or os.environ.get("OMP_PYFLUENT_PROFILE_MANIFEST", "").strip()
    )
    if manifest_raw and Path(manifest_raw).is_file():
        if ansys_root is not None:
            from pyfluent_mcp_compat.profile import package_versions, verify_profile

            verdict = verify_profile(
                Path(manifest_raw),
                runtime=runtime_info,
                packages=package_versions(),
                require_recorded_fingerprint=False,
            )
            checks.append({
                "name": "runtime_profile",
                "status": "OK" if verdict["status"] == "EVIDENCE-COMPLETE" else "DEGRADED",
                "manifest": manifest_raw,
                "profile_status": verdict["status"],
                "reasons": verdict["reasons"],
            })
        else:
            checks.append({
                "name": "runtime_profile",
                "status": "DEGRADED",
                "manifest": manifest_raw,
                "detail": "manifest present but Ansys v242 root not found to verify against",
            })
    else:
        checks.append({
            "name": "runtime_profile",
            "status": "DEGRADED",
            "detail": "no runtime profile manifest configured (required for v242 SP0 live mutations)",
        })

    # 4. Workspace writability
    ws = Path(cfg.workspace_root) if cfg else default_workspace_root()
    ws_ok = ws.is_dir() and os.access(ws, os.W_OK)
    checks.append({
        "name": "workspace",
        "status": "OK" if ws_ok else "DEGRADED",
        "path": str(ws),
        "detail": "writable" if ws_ok else "directory missing or not writable; run 'omp-fluent setup'",
    })

    # 5. Optional extras
    fig_mods = {m: _check_optional_module(m) for m in ("matplotlib", "pyvista", "vtk")}
    checks.append({
        "name": "extra_figures",
        "status": "OK" if all(fig_mods.values()) else "OPTIONAL_MISSING",
        "modules": fig_mods,
        "hint": "" if all(fig_mods.values()) else "Install with: pip install omp-fluent-mcp[figures]",
    })
    for opt_name, val in (
        ("optional_dpf", cfg.dpf_python if cfg else os.environ.get("OMP_PYFLUENT_DPF_PYTHON", "")),
        ("optional_workbench", cfg.workbench_python if cfg else os.environ.get("OMP_PYFLUENT_WORKBENCH_PYTHON", "")),
        ("optional_pvpython", cfg.pvpython if cfg else os.environ.get("OMP_PYFLUENT_PVPYTHON", "")),
    ):
        present = bool(val and Path(val).is_file())
        checks.append({
            "name": opt_name,
            "status": "OK" if present else "OPTIONAL_MISSING",
            "path": val or None,
        })

    if target == "offline":
        for check in checks:
            if check["name"] in {"ansys_v242", "license_env", "runtime_profile"}:
                check["live_status"] = check["status"]
                check["status"] = "NOT_REQUIRED"
    if handshake:
        try:
            import asyncio
            from .transport_check import probe
            doc = build_mcp_config(server=server, config_path=cfg_path)
            entry = next(iter(doc["mcpServers"].values()))
            checks.append(asyncio.run(probe(entry, toolkit=server == "toolkit")))
        except Exception as exc:
            checks.append(dict(name="mcp_handshake", status="FAIL", detail=type(exc).__name__))
    # Overall status: FAIL only if core Ansys or config syntax failed
    core_failed = any(c["status"] == "FAIL" for c in checks)
    degraded = any(c["status"] == "DEGRADED" for c in checks)
    overall = "FAIL" if core_failed else ("DEGRADED" if degraded else "OK")
    return {
        "package": "omp-fluent-mcp",
        "version": __version__,
        "status": overall,
        "policy_mode": cfg.policy_mode if cfg else DEFAULT_DISTRIBUTED_POLICY,
        "tool_profile": cfg.tool_profile if cfg else DEFAULT_DISTRIBUTED_TOOL_PROFILE,
        "checks": checks,
    }


def build_mcp_config(
    *,
    client: str = "antigravity",
    server: str = "pyfluent-compat",
    policy: str | None = None,
    tool_profile: str | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Generate a client-ready MCP JSON config snippet with absolute paths and zero secrets."""
    cfg_path = config_path or default_config_path()
    cfg = load_config(cfg_path) or OmpFluentConfig()

    eff_policy = policy or cfg.policy_mode or DEFAULT_DISTRIBUTED_POLICY
    eff_profile = tool_profile or cfg.tool_profile or DEFAULT_DISTRIBUTED_TOOL_PROFILE
    if eff_policy not in VALID_POLICIES:
        raise ValueError(f"invalid policy {eff_policy!r}")
    if eff_profile not in VALID_TOOL_PROFILES:
        raise ValueError(f"invalid tool_profile {eff_profile!r}")

    if server == "toolkit":
        cmd = _find_script_executable("omp-cfd-toolkit-mcp")
        server_key = "omp-cfd-toolkit"
    else:
        cmd = _find_script_executable("omp-pyfluent-mcp")
        server_key = "pyfluent-compat"

    env: dict[str, str] = {
        "FLUIDS_MCP_LOG_LEVEL": "INFO",
        "OMP_FLUENT_CONFIG": str(cfg_path.resolve()),
        "OMP_FLUENT_POLICY": eff_policy,
        "OMP_FLUENT_TOOL_PROFILE": eff_profile,
        "OMP_FLUENT_WORKSPACE": str(Path(cfg.workspace_root).expanduser().resolve()),
    }
    if server != "toolkit":
        ansys_root = cfg.ansys_root
        if not ansys_root:
            detected, _ = detect_ansys_v242()
            if detected is not None:
                ansys_root = str(detected)
        if ansys_root:
            env["AWP_ROOT242"] = ansys_root
        env.update(profile_environment(cfg))
    if cfg.dpf_python:
        env["OMP_PYFLUENT_DPF_PYTHON"] = str(Path(cfg.dpf_python).expanduser().resolve())
    if cfg.workbench_python:
        env["OMP_PYFLUENT_WORKBENCH_PYTHON"] = str(Path(cfg.workbench_python).expanduser().resolve())
    if cfg.pvpython:
        env["OMP_PYFLUENT_PVPYTHON"] = str(Path(cfg.pvpython).expanduser().resolve())

    entry: dict[str, Any] = {
        "type": "stdio",
        "command": cmd,
        "env": env,
    }
    if cmd == str(Path(sys.executable).resolve()):
        module = "toolkit_server" if server == "toolkit" else "server"
        entry["args"] = ["-m", "pyfluent_mcp_compat." + module]
    # VS Code uses top-level "servers"; Antigravity / Claude / OMP use "mcpServers"
    root_key = "servers" if client.lower() == "vscode" else "mcpServers"
    return {root_key: {server_key: entry}}


__all__ = ["build_mcp_config", "run_doctor", "run_setup"]
