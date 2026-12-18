from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Mapping

from .compatibility import CompatibilityInput, CompatibilityReport, evaluate_compatibility
from .profile import verify_profile


_PACKAGE_NAMES = ("ansys-fluent-core", "ansys-fluent-mcp", "ansys-units", "ansys-api-fluent")


def installed_package_versions() -> dict[str, str]:
    from importlib import metadata  # lazy: importlib.metadata costs ~115 ms at startup

    versions: dict[str, str] = {}
    for name in _PACKAGE_NAMES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = "missing"
    return versions


def _read_assignment(path: Path, name: str) -> str | None:
    if not path.is_file():
        return None
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    return None


def _schema_info(generated_root: Path, preferred: str | None) -> tuple[str | None, int | None]:
    candidates = sorted(generated_root.glob("v*/fluent_version.py"))
    if preferred:
        exact = generated_root / f"v{preferred}" / "fluent_version.py"
        if exact.is_file():
            candidates = [exact]
    if not candidates:
        dirs = sorted(p.name for p in generated_root.glob("v[0-9][0-9][0-9]") if p.is_dir())
        if preferred and (generated_root / f"v{preferred}").is_dir():
            return preferred, None
        if dirs:
            return dirs[0][1:], None
        return None, None
    source = candidates[0]
    version = _read_assignment(source, "FLUENT_VERSION") or source.parent.name.removeprefix("v")
    branch = _read_assignment(source, "FLUENT_BRANCH") or ""
    match = re.search(r"SP(\d+)", branch, flags=re.IGNORECASE)
    return version, int(match.group(1)) if match else None


def _product_version(ansys_root: Path, schema_version: str | None) -> str:
    match = re.fullmatch(r"v(\d{3})", ansys_root.name, flags=re.IGNORECASE)
    compact = match.group(1) if match else schema_version
    if compact and len(compact) == 3:
        return f"{int(compact[:2])}.{int(compact[2])}.0"
    return "unknown"


def _service_pack(ansys_root: Path) -> int | None:
    path = ansys_root / "installer" / "splevel.txt"
    if not path.is_file():
        return None
    match = re.search(r"\d+", path.read_text(encoding="utf-8", errors="replace"))
    return int(match.group()) if match else None

def _build_id(ansys_root: Path) -> str | None:
    path = ansys_root / "fluent" / "FLUENT.Build.win64"
    if not path.is_file():
        return None
    match = re.search(
        r"Build\s+Id:\s*(\d+)",
        path.read_text(encoding="utf-8", errors="replace"),
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else None


@dataclass(frozen=True)
class ProfileFact:
    """What a configured profile manifest proves about this installation."""

    #: "none" | "read-only" | "mutation-verified"
    state: str
    #: True only when verify_profile (fingerprints + runtime/package match) passed.
    manifest_verified: bool
    #: ``source.service_pack`` recorded in the manifest, or None.
    manifest_service_pack: int | None
    manifest_profile_id: str | None


def _runtime_profile(
    manifest_path: Path | None,
    *,
    ansys_root: Path,
    product_version: str,
    service_pack: int | None,
    package_versions: Mapping[str, str],
) -> "ProfileFact":
    """Classify the configured profile manifest and what it actually proves."""
    if manifest_path is None or not manifest_path.is_file():
        return ProfileFact("none", False, None, None)
    runtime = {
        "product_version": product_version,
        "service_pack": service_pack,
        "build_id": _build_id(ansys_root),
    }
    try:
        result = verify_profile(
            manifest_path,
            runtime=runtime,
            packages=package_versions,
            require_recorded_fingerprint=True,
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ProfileFact("none", False, None, None)

    source = manifest.get("source", {})
    recorded = source.get("service_pack")
    recorded_sp = (
        int(recorded)
        if isinstance(recorded, (int, float)) and not isinstance(recorded, bool)
        else None
    )
    profile_id = manifest.get("profile_id")
    verified = result["status"] == "EVIDENCE-COMPLETE"
    if not verified:
        return ProfileFact("none", False, recorded_sp, profile_id)

    verification = manifest.get("verification", {})
    required_passes = {
        "mcp_empty_session",
        "runtime_settings_classes",
        "external_settings_schema",
        "solver_codegen",
        "meshing_codegen",
        "catalog_load",
        "catalog_search",
    }
    if any(verification.get(name) != "PASS" for name in required_passes):
        return ProfileFact("none", True, recorded_sp, profile_id)
    if (
        manifest.get("operating_mode") == "experimental-controlled"
        and verification.get("settings_mutation") == "PASS"
    ):
        return ProfileFact("mutation-verified", True, recorded_sp, profile_id)
    if manifest.get("operating_mode") == "experimental-read-only":
        return ProfileFact("read-only", True, recorded_sp, profile_id)
    return ProfileFact("none", True, recorded_sp, profile_id)




def discover_environment(
    *,
    ansys_root: Path,
    generated_root: Path,
    package_versions: Mapping[str, str] | None = None,
    legacy_verified: bool,
    profile_manifest: Path | None = None,
) -> CompatibilityReport:
    versions = dict(package_versions or installed_package_versions())
    preferred_match = re.fullmatch(r"v(\d{3})", ansys_root.name, flags=re.IGNORECASE)
    preferred = preferred_match.group(1) if preferred_match else None
    schema_version, schema_sp_from_tree = _schema_info(generated_root, preferred)
    product_version = _product_version(ansys_root, schema_version)
    service_pack = _service_pack(ansys_root)
    profile = _runtime_profile(
        profile_manifest,
        ansys_root=ansys_root,
        product_version=product_version,
        service_pack=service_pack,
        package_versions=versions,
    )

    schema_service_pack = schema_sp_from_tree
    if schema_sp_from_tree is not None:
        schema_sp_source = "generated-tree"
        schema_sp_evidence = (
            f"generated tree v{schema_version}/fluent_version.py carries FLUENT_BRANCH"
        )
    else:
        schema_sp_source = "unavailable"
        schema_sp_evidence = (
            "the generated tree carries no service pack, so schema_service_pack "
            "stays unknown; a profile manifest records the installation service "
            "pack separately and is never copied onto the schema, and the pack "
            "is never guessed from a directory name"
        )

    return evaluate_compatibility(
        CompatibilityInput(
            fluent_version=product_version,
            fluent_service_pack=service_pack,
            pyfluent_version=versions.get("ansys-fluent-core", "missing"),
            mcp_version=versions.get("ansys-fluent-mcp", "missing"),
            units_version=versions.get("ansys-units", "missing"),
            schema_version=schema_version,
            schema_service_pack=schema_service_pack,
            legacy_verified=legacy_verified,
            schema_service_pack_source=schema_sp_source,
            schema_service_pack_evidence=schema_sp_evidence,
            runtime_profile=profile.state,
        )
    )
