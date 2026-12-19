"""Machine-local configuration and Ansys 2024 R2 (v242) discovery for ``omp-fluent-mcp``.

All machine-specific paths (Ansys v242 install root, license server, local
runtime profile, workspace root, optional DPF/Workbench/ParaView paths, and
governance policy) live in a user-local ``config.toml`` that is never checked
into git.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import string
import sys
import tomllib
from typing import Any

SUPPORTED_ANSYS_VERSION = "242"
VALID_POLICIES = frozenset({"standard", "strict"})
from .tool_profiles import VALID_TOOL_PROFILES

DEFAULT_DISTRIBUTED_POLICY = "standard"
DEFAULT_DISTRIBUTED_TOOL_PROFILE = "core"


def default_config_dir() -> Path:
    """Return the per-user configuration directory (OS-appropriate)."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "omp-fluent"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "omp-fluent"
    return Path.home() / ".config" / "omp-fluent"


def default_data_dir() -> Path:
    """Return the per-user local data directory for generated profiles."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            return Path(local) / "omp-fluent"
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / "omp-fluent"
    return Path.home() / ".local" / "share" / "omp-fluent"


def default_config_path() -> Path:
    """Return the active config file path (honoring ``OMP_FLUENT_CONFIG``)."""
    override = os.environ.get("OMP_FLUENT_CONFIG", "").strip().strip('"')
    if override:
        return Path(override).expanduser()
    return default_config_dir() / "config.toml"


def default_profile_dir() -> Path:
    return default_data_dir() / "profiles" / "v242"


def default_workspace_root() -> Path:
    override = os.environ.get("OMP_FLUENT_WORKSPACE", "").strip().strip('"')
    if override:
        return Path(override).expanduser()
    return Path.home() / "omp-fluent-workspace"


def _is_valid_ansys_v242_root(candidate: Path) -> bool:
    if not candidate.is_dir():
        return False
    if candidate.name.lower() != "v242":
        return False
    return (candidate / "fluent").is_dir() or (candidate / "installer").is_dir()


def _registry_ansys_v242_candidates() -> list[Path]:
    if sys.platform != "win32":
        return []
    candidates: list[Path] = []
    try:
        import winreg

        for subkey in (
            r"SOFTWARE\Ansys, Inc.\ANSYS\v242",
            r"SOFTWARE\Ansys, Inc.\v242",
            r"SOFTWARE\WOW6432Node\Ansys, Inc.\ANSYS\v242",
        ):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey) as key:
                    for val_name in ("InstallDir", "AWP_ROOT242", "RootDir"):
                        try:
                            val, _ = winreg.QueryValueEx(key, val_name)
                        except OSError:
                            continue
                        if isinstance(val, str) and val.strip():
                            p = Path(val.strip().strip('"'))
                            candidates.append(p / "v242" if p.name.lower() != "v242" else p)
            except OSError:
                continue
    except Exception:
        return []
    return candidates


def detect_ansys_v242(explicit_root: str | Path | None = None) -> tuple[Path | None, str]:
    """Detect the local Ansys 2024 R2 (v242) installation without hardcoded drives.

    Returns ``(path, source)`` where ``source`` describes how it was found, or
    ``(None, reason)`` if not detected.
    """
    if explicit_root:
        p = Path(str(explicit_root).strip().strip('"')).expanduser()
        if _is_valid_ansys_v242_root(p):
            return p.resolve(), "explicit"
        if (p / "v242").is_dir() and _is_valid_ansys_v242_root(p / "v242"):
            return (p / "v242").resolve(), "explicit"
        return None, f"explicit path is not a valid Ansys v242 installation: {p}"

    env_val = os.environ.get("AWP_ROOT242", "").strip().strip('"')
    if env_val:
        p = Path(env_val).expanduser()
        if _is_valid_ansys_v242_root(p):
            return p.resolve(), "env:AWP_ROOT242"

    for reg_cand in _registry_ansys_v242_candidates():
        if _is_valid_ansys_v242_root(reg_cand):
            return reg_cand.resolve(), "registry"

    # Standard OS Program Files directories
    prog_candidates: list[Path] = []
    for env_key in ("ProgramFiles", "ProgramW6432"):
        val = os.environ.get(env_key, "").strip().strip('"')
        if val:
            prog_candidates.append(Path(val) / "ANSYS Inc" / "v242")
    if sys.platform != "win32":
        prog_candidates.extend(
            [Path("/usr/ansys_inc/v242"), Path("/opt/ansys_inc/v242")]
        )
    else:
        # Dynamically check mounted drives for <Drive>:\Program Files\ANSYS Inc\v242
        for letter in string.ascii_uppercase:
            drive_root = Path(f"{letter}:\\")
            if drive_root.exists():
                prog_candidates.append(drive_root / "Program Files" / "ANSYS Inc" / "v242")

    seen: set[str] = set()
    for cand in prog_candidates:
        key = str(cand).lower()
        if key in seen:
            continue
        seen.add(key)
        if _is_valid_ansys_v242_root(cand):
            return cand.resolve(), "filesystem-probe"

    return None, "Ansys 2024 R2 (v242) not found; set AWP_ROOT242 or pass --ansys-root"


def detect_ansys_install_parent(explicit_root: str | Path | None = None) -> Path | None:
    """Return the parent ``ANSYS Inc`` directory containing ``Shared Files``."""
    v242, _ = detect_ansys_v242(explicit_root)
    if v242 is not None:
        return v242.parent
    return None


@dataclass
class OmpFluentConfig:
    ansys_version: str = SUPPORTED_ANSYS_VERSION
    ansys_root: str = ""
    license_file: str = ""
    profile_dir: str = field(default_factory=lambda: str(default_profile_dir()))
    profile_manifest: str = ""
    workspace_root: str = field(default_factory=lambda: str(default_workspace_root()))
    policy_mode: str = DEFAULT_DISTRIBUTED_POLICY
    tool_profile: str = DEFAULT_DISTRIBUTED_TOOL_PROFILE
    dpf_python: str = ""
    workbench_python: str = ""
    pvpython: str = ""

    def to_toml(self) -> str:
        def _q(val: str) -> str:
            escaped = val.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'

        lines = [
            "# Machine-local configuration for omp-fluent-mcp (do not commit to git)",
            "[ansys]",
            f"version = {_q(self.ansys_version)}",
            f"root = {_q(self.ansys_root)}",
            f"license_file = {_q(self.license_file)}",
            "",
            "[runtime]",
            f"profile_dir = {_q(self.profile_dir)}",
            f"profile_manifest = {_q(self.profile_manifest)}",
            "",
            "[workspace]",
            f"root = {_q(self.workspace_root)}",
            "",
            "[policy]",
            f"mode = {_q(self.policy_mode)}",
            f"tool_profile = {_q(self.tool_profile)}",
            "",
            "[optional]",
            f"dpf_python = {_q(self.dpf_python)}",
            f"workbench_python = {_q(self.workbench_python)}",
            f"pvpython = {_q(self.pvpython)}",
            "",
        ]
        return "\n".join(lines)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "OmpFluentConfig":
        ansys = raw.get("ansys") or {}
        runtime = raw.get("runtime") or {}
        workspace = raw.get("workspace") or {}
        policy = raw.get("policy") or {}
        optional = raw.get("optional") or {}
        mode = str(policy.get("mode") or DEFAULT_DISTRIBUTED_POLICY).strip().lower()
        if mode not in VALID_POLICIES:
            raise ValueError(f"invalid policy.mode {mode!r}; expected one of {sorted(VALID_POLICIES)}")
        tprof = str(policy.get("tool_profile") or DEFAULT_DISTRIBUTED_TOOL_PROFILE).strip().lower()
        if tprof not in VALID_TOOL_PROFILES:
            raise ValueError(
                f"invalid policy.tool_profile {tprof!r}; expected one of {sorted(VALID_TOOL_PROFILES)}"
            )
        return cls(
            ansys_version=str(ansys.get("version") or SUPPORTED_ANSYS_VERSION),
            ansys_root=str(ansys.get("root") or ""),
            license_file=str(ansys.get("license_file") or ""),
            profile_dir=str(runtime.get("profile_dir") or default_profile_dir()),
            profile_manifest=str(runtime.get("profile_manifest") or ""),
            workspace_root=str(workspace.get("root") or default_workspace_root()),
            policy_mode=mode,
            tool_profile=tprof,
            dpf_python=str(optional.get("dpf_python") or ""),
            workbench_python=str(optional.get("workbench_python") or ""),
            pvpython=str(optional.get("pvpython") or ""),
        )


def load_config(path: Path | None = None) -> OmpFluentConfig | None:
    """Load ``config.toml`` if it exists; return ``None`` when absent."""
    cfg_path = path or default_config_path()
    if not cfg_path.is_file():
        return None
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    return OmpFluentConfig.from_dict(raw)


def save_config(cfg: OmpFluentConfig, path: Path | None = None) -> Path:
    """Write ``config.toml`` atomically and return its path.

    The previous file stays intact if serialization or replacement fails.
    """
    cfg_path = path or default_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".toml.tmp")
    try:
        tmp.write_text(cfg.to_toml(), encoding="utf-8")
        os.replace(tmp, cfg_path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return cfg_path


def _config_for_resolution(config_path: Path | None = None) -> OmpFluentConfig | None:
    """Load the selected config when a path is explicit or OMP_FLUENT_CONFIG is set.

    Library callers keep deterministic defaults; the CLI launcher passes the
    default machine-local config path explicitly so a bare ``omp-pyfluent-mcp``
    invocation honors ``omp-fluent setup`` without extra environment variables.
    """
    if config_path is not None:
        return load_config(config_path)
    if os.environ.get("OMP_FLUENT_CONFIG"):
        return load_config()
    return None


def resolve_policy_mode(
    explicit: str | None = None,
    *,
    default: str = "strict",
    config_path: Path | None = None,
) -> str:
    """Resolve active policy mode (explicit > env > config > default)."""
    if explicit is not None:
        val = explicit.strip().lower()
        if val not in VALID_POLICIES:
            raise ValueError(f"invalid policy {explicit!r}; expected one of {sorted(VALID_POLICIES)}")
        return val
    env_val = os.environ.get("OMP_FLUENT_POLICY", "").strip().lower()
    if env_val:
        if env_val not in VALID_POLICIES:
            raise ValueError(f"invalid OMP_FLUENT_POLICY={env_val!r}; expected one of {sorted(VALID_POLICIES)}")
        return env_val
    cfg = _config_for_resolution(config_path)
    if cfg is not None:
        return cfg.policy_mode
    return default


def resolve_tool_profile(
    explicit: str | None = None,
    *,
    default: str = "full",
    config_path: Path | None = None,
) -> str:
    """Resolve active MCP tool profile (explicit > env > config > default)."""
    if explicit is not None:
        val = explicit.strip().lower()
        if val not in VALID_TOOL_PROFILES:
            raise ValueError(
                f"invalid tool_profile {explicit!r}; expected one of {sorted(VALID_TOOL_PROFILES)}"
            )
        return val
    env_val = os.environ.get("OMP_FLUENT_TOOL_PROFILE", "").strip().lower()
    if env_val:
        if env_val not in VALID_TOOL_PROFILES:
            raise ValueError(
                f"invalid OMP_FLUENT_TOOL_PROFILE={env_val!r}; expected one of {sorted(VALID_TOOL_PROFILES)}"
            )
        return env_val
    cfg = _config_for_resolution(config_path)
    if cfg is not None:
        return cfg.tool_profile
    return default


def profile_environment(cfg: OmpFluentConfig) -> dict[str, str]:
    """Publish all runtime paths together. The live backend still verifies the profile."""
    if not cfg.profile_manifest or not cfg.profile_dir:
        return {}
    root = Path(cfg.profile_dir).expanduser().resolve()
    manifest = Path(cfg.profile_manifest).expanduser().resolve()
    api = root / "api_tree" / "api_objects.json"
    if not manifest.is_file() or not api.is_file() or not (root / "v242").is_dir():
        raise ValueError("incomplete v242 runtime profile (manifest, api_tree, v242)")
    return {"PYFLUENT_CODEGEN_OUTDIR": str(root), "FLUIDS_MCP_API_OBJECTS_PATH": str(api),
            "PYFLUENT_USE_RUNTIME_PYTHON_CLASSES": "1", "OMP_PYFLUENT_CATALOG_VERSION": SUPPORTED_ANSYS_VERSION,
            "OMP_PYFLUENT_PROFILE_MANIFEST": str(manifest)}


def apply_config_to_environment(cfg: OmpFluentConfig) -> None:
    """Populate MCP runtime env vars from config without overriding explicit values."""
    if cfg.ansys_root:
        os.environ.setdefault("AWP_ROOT242", str(cfg.ansys_root))
    if cfg.license_file:
        os.environ.setdefault("ANSYSLMD_LICENSE_FILE", str(cfg.license_file))
    for key, value in profile_environment(cfg).items():
        os.environ.setdefault(key, value)
    if cfg.workspace_root:
        os.environ.setdefault("OMP_FLUENT_WORKSPACE", str(cfg.workspace_root))
    for env_name, value in (
        ("OMP_PYFLUENT_DPF_PYTHON", cfg.dpf_python),
        ("OMP_PYFLUENT_WORKBENCH_PYTHON", cfg.workbench_python),
        ("OMP_PYFLUENT_PVPYTHON", cfg.pvpython),
    ):
        if value:
            os.environ.setdefault(env_name, str(value))


def validate_v242_version(ansys_root: Path) -> tuple[bool, str]:
    """Verify the target root is Ansys 2024 R2 (v242)."""
    match = re.search(r"v(\d{3})", ansys_root.name, re.IGNORECASE)
    if not match:
        return False, f"directory name {ansys_root.name!r} does not end with v242"
    ver = match.group(1)
    if ver != SUPPORTED_ANSYS_VERSION:
        return False, f"detected Ansys v{ver}, but omp-fluent-mcp supports Ansys 2024 R2 (v242) only"
    if not ((ansys_root / "fluent").is_dir() or (ansys_root / "installer").is_dir()):
        return False, f"{ansys_root} does not look like a complete Ansys v242 installation"
    return True, "v242"


__all__ = [
    "DEFAULT_DISTRIBUTED_POLICY",
    "DEFAULT_DISTRIBUTED_TOOL_PROFILE",
    "OmpFluentConfig",
    "SUPPORTED_ANSYS_VERSION",
    "apply_config_to_environment",
    "VALID_POLICIES",
    "VALID_TOOL_PROFILES",
    "default_config_dir",
    "default_config_path",
    "default_data_dir",
    "default_profile_dir",
    "default_workspace_root",
    "detect_ansys_install_parent",
    "detect_ansys_v242",
    "load_config",
    "resolve_policy_mode",
    "resolve_tool_profile",
    "save_config",
    "validate_v242_version",
]
