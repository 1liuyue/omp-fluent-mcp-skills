from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
import tempfile
from typing import Literal

from ._upstream_bridge import install_help_resolver_and_cache

_V_SETTINGS_RE = re.compile(r"(?:^|[\\/])v(\d+)[\\/]solver[\\/]settings\.py$")
_LEGACY_SETTINGS_RE = re.compile(r"(?:^|[\\/])settings_(\d+)\.py$")


@dataclass(frozen=True)
class CatalogPolicy:
    session_version: str
    catalog_version: str | None
    catalog_available: bool
    mode: Literal["catalog-with-live-confirmation", "live-probe-primary", "live-only"]
    require_live_probe_before_write: bool
    allow_near_match: bool
    warning_code: str | None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def choose_catalog_policy(*, session_version: str, catalog_version: str | None) -> CatalogPolicy:
    if catalog_version is None:
        return CatalogPolicy(
            session_version=session_version,
            catalog_version=None,
            catalog_available=False,
            mode="live-only",
            require_live_probe_before_write=True,
            allow_near_match=False,
            warning_code="catalog-unavailable",
        )
    if catalog_version != session_version:
        return CatalogPolicy(
            session_version=session_version,
            catalog_version=catalog_version,
            catalog_available=True,
            mode="live-probe-primary",
            require_live_probe_before_write=True,
            allow_near_match=False,
            warning_code="catalog-session-version-mismatch",
        )
    return CatalogPolicy(
        session_version=session_version,
        catalog_version=catalog_version,
        catalog_available=True,
        mode="catalog-with-live-confirmation",
        require_live_probe_before_write=True,
        allow_near_match=True,
        warning_code=None,
    )


def resolve_settings_help_file() -> Path:
    """Locate PyFluent generated solver settings.py (vNNN/solver/settings.py or settings_NNN.py)."""
    from importlib import metadata  # lazy: importlib.metadata costs ~115 ms at startup

    preferred_ver = os.getenv("OMP_PYFLUENT_CATALOG_VERSION", "").strip()
    codegen_raw = os.getenv("PYFLUENT_CODEGEN_OUTDIR", "").strip().strip('"')
    if codegen_raw:
        outdir = Path(codegen_raw)
        if preferred_ver:
            preferred_path = outdir / f"v{preferred_ver}" / "solver" / "settings.py"
            if preferred_path.is_file():
                return preferred_path
        outdir_candidates: list[tuple[int, Path]] = []
        for pattern, regex in (
            ("v*/solver/settings.py", _V_SETTINGS_RE),
            ("solver/settings_*.py", _LEGACY_SETTINGS_RE),
        ):
            for candidate in outdir.glob(pattern):
                if not candidate.is_file():
                    continue
                match = regex.search(str(candidate))
                ver_num = int(match.group(1)) if match else 0
                outdir_candidates.append((ver_num, candidate))
        if outdir_candidates:
            outdir_candidates.sort(key=lambda item: item[0])
            return outdir_candidates[-1][1]

    package_files = metadata.files("ansys-fluent-core") or ()
    pkg_candidates: list[tuple[int, int, Path]] = []
    for pkg_path in package_files:
        raw = str(pkg_path)
        if "generated" not in pkg_path.parts or "solver" not in pkg_path.parts:
            continue
        match = _V_SETTINGS_RE.search(raw) or _LEGACY_SETTINGS_RE.search(raw)
        if not match:
            continue
        ver_str = match.group(1)
        located = Path(pkg_path.locate())
        if not located.is_file():
            continue
        is_preferred = 1 if (preferred_ver and ver_str == preferred_ver) else 0
        pkg_candidates.append((is_preferred, int(ver_str), located))
    if not pkg_candidates:
        raise FileNotFoundError(
            "ansys-fluent-core must include generated solver settings.py or settings_*.py files."
        )
    pkg_candidates.sort(key=lambda item: (item[0], item[1]))
    return pkg_candidates[-1][2]


def resolve_help_cache_dir() -> Path:
    """Return a writable workspace-local cache directory for api_help JSON maps.

    Avoids writing to ``$HOME/.ansys-fluent-mcp/cache`` which can fail with
    PermissionError inside restricted sandboxes and force repeated regex
    re-extraction of multi-MB generated ``settings.py`` files.
    """
    override = os.getenv("OMP_PYFLUENT_HELP_CACHE_DIR", "").strip().strip('"')
    if override:
        base = Path(override)
    else:
        env_cache = os.getenv("FLUENT_MCP_CACHE_DIR", "").strip().strip('"')
        if env_cache:
            base = Path(env_cache)
        else:
            workspace_runtime = Path.cwd() / ".omp" / "runtime" / "pyfluent-profiles" / "cache"
            if (Path.cwd() / ".omp").is_dir():
                base = workspace_runtime
            else:
                base = Path(tempfile.gettempdir()) / "omp-pyfluent-help-cache"
    try:
        base.mkdir(parents=True, exist_ok=True)
        return base
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "omp-pyfluent-help-cache"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def install_api_help_patch() -> bool:
    """Patch ansys-fluent-mcp api_help to locate PyFluent 0.43+ settings.py and use a writable cache."""
    return install_help_resolver_and_cache(
        resolve_settings_help_file,
        resolve_help_cache_dir,
    )
