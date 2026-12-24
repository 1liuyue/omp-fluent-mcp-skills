"""Merge-safe machine-local configuration (`config.toml`) for OMP Fluent (F3 hardened)."""
from __future__ import annotations

import json
import os
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence

from omp_platform.security import atomic_write_text

_CLEARABLE_FIELDS = frozenset(
    {
        "ansys_root",
        "license_file",
        "profile_dir",
        "workspace_root",
        "dpf_python",
        "workbench_python",
        "gmsh_python",
        "pvpython",
        "freecad_exe",
        "require_tty",
        "require_hmac_ttl",
    }
)


@dataclass
class OmpFluentConfig:
    schema_version: int = 1
    ansys_root: str | None = None
    license_file: str | None = None
    profile_dir: str | None = None
    workspace_root: str | None = None
    dpf_python: str | None = None
    workbench_python: str | None = None
    gmsh_python: str | None = None
    pvpython: str | None = None
    freecad_exe: str | None = None
    require_tty: bool | None = None
    require_hmac_ttl: bool | None = None


def default_config_path() -> Path:
    env_override = os.environ.get("OMP_FLUENT_CONFIG", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "omp-fluent" / "config.toml"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "omp-fluent" / "config.toml"
    return Path.home() / ".config" / "omp-fluent" / "config.toml"


def _validate_config_field(key: str, val: Any, *, source: str) -> None:
    if key == "schema_version":
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise ValueError(
                f"Invalid config field 'schema_version' in {source}: expected positive int, got {val!r}"
            )
    elif key in {"require_tty", "require_hmac_ttl"}:
        if val is not None and not isinstance(val, bool):
            raise ValueError(
                f"Invalid config field {key!r} in {source}: expected bool, got {type(val).__name__}"
            )
    elif val is not None and not isinstance(val, str):
        raise ValueError(
            f"Invalid config field {key!r} in {source}: expected str, got {type(val).__name__}"
        )


def load_config(path: Path | None = None) -> OmpFluentConfig:
    cfg_path = path or default_config_path()
    if not cfg_path.is_file():
        return OmpFluentConfig()
    try:
        raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid TOML in config file {cfg_path}: {exc}") from exc
    valid_keys = set(asdict(OmpFluentConfig()).keys())
    filtered: dict[str, Any] = {}
    for k, v in raw.items():
        if k not in valid_keys:
            continue
        _validate_config_field(k, v, source=str(cfg_path))
        filtered[k] = v
    return OmpFluentConfig(**filtered)


def _render_toml(cfg: OmpFluentConfig) -> str:
    lines = [f"schema_version = {cfg.schema_version}"]
    for key, val in asdict(cfg).items():
        if key == "schema_version" or val is None:
            continue
        lines.append(f"{key} = {json.dumps(val, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def _redact(data: dict[str, Any]) -> dict[str, Any]:
    redacted = dict(data)
    if redacted.get("license_file"):
        redacted["license_file"] = "<REDACTED_LICENSE>"
    return redacted


def merge_update_config(
    *,
    config_path: Path | None = None,
    updates: dict[str, str | bool | None] | None = None,
    clear_fields: Sequence[str] = (),
    reset: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Merge-safe config update: preserves omitted fields, supports --dry-run, --clear, --reset."""
    cfg_path = config_path or default_config_path()
    before = OmpFluentConfig() if reset else load_config(cfg_path)
    merged_dict = asdict(before)

    for field_name in clear_fields:
        norm = field_name.replace("-", "_")
        if norm not in _CLEARABLE_FIELDS:
            raise ValueError(f"Unknown clear field: {field_name!r}")
        merged_dict[norm] = None

    for key, val in (updates or {}).items():
        if val is None:
            continue
        if key not in merged_dict:
            raise ValueError(f"Unknown config field: {key!r}")
        _validate_config_field(key, val, source="updates")
        merged_dict[key] = val

    after = OmpFluentConfig(**merged_dict)
    diff = {
        k: {"before": _redact(asdict(before))[k], "after": _redact(asdict(after))[k]}
        for k in merged_dict
        if asdict(before)[k] != asdict(after)[k]
    }

    if not dry_run:
        atomic_write_text(cfg_path, _render_toml(after))

    return {
        "schema_version": 1,
        "config_path": str(cfg_path),
        "dry_run": dry_run,
        "reset": reset,
        "changed_fields": sorted(diff.keys()),
        "diff": diff,
    }
