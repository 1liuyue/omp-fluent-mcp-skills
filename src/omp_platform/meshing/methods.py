"""Three orthogonal meshing methods registry, selection manifest, and external mesh registration."""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omp_platform.meshing.h5_audit import audit_mesh_h5, evaluate_mesh_quality
from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


@dataclass(frozen=True)
class MeshingMethodSpec:
    """Contract for one of the three orthogonal meshing methods."""

    method_id: str
    title: str
    license_note: str
    requires_fluent_meshing: bool
    requires_gmsh: bool
    fallback_method: str
    output_subdir: str


MESHING_METHODS: dict[str, MeshingMethodSpec] = {
    "fluent-watertight-polyhexcore": MeshingMethodSpec(
        method_id="fluent-watertight-polyhexcore",
        title="Fluent Watertight Poly-Hexcore (Default)",
        license_note="Requires Ansys Fluent 24.2 SP0 Meshing license.",
        requires_fluent_meshing=True,
        requires_gmsh=False,
        fallback_method="gmsh-hxt-bl-poly",
        output_subdir="setup/mesh/fluent-watertight-polyhexcore",
    ),
    "gmsh-hxt-bl-poly": MeshingMethodSpec(
        method_id="gmsh-hxt-bl-poly",
        title="Gmsh HXT + BoundaryLayer + Fluent Polyhedra Ingest",
        license_note="NOTICE: Gmsh Plugin(BoundaryLayer) is licensed under AGPLv3; review compliance before redistribution.",
        requires_fluent_meshing=False,
        requires_gmsh=True,
        fallback_method="fluent-watertight-polyhexcore",
        output_subdir="setup/mesh/gmsh-hxt-bl-poly",
    ),
    "external-mesh-import": MeshingMethodSpec(
        method_id="external-mesh-import",
        title="External Mesh Import Adapter (.msh.h5 / .cgns / .cas.h5)",
        license_note="No meshing generator dependency; imports externally generated meshes with provenance.",
        requires_fluent_meshing=False,
        requires_gmsh=False,
        fallback_method="fluent-watertight-polyhexcore",
        output_subdir="setup/mesh/external-mesh-import",
    ),
}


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


def select_meshing_method(
    run_dir: str | Path,
    *,
    method_id: str,
    mesh_file: str | Path,
    quality_metrics: dict[str, Any],
    profile: str = "internal-steady-rans",
    producer_tool: str | None = None,
    mesh_topology: str = "poly-hexcore",
    coord_unit: str = "unknown",
) -> dict[str, Any]:
    """Validate a candidate mesh under `setup/mesh/<method_id>/` and record `setup/mesh/selected.json`.

    Never overwrites meshes produced by other methods; refuses selection if quality gate is BLOCKED/FAIL.
    """
    if method_id not in MESHING_METHODS:
        raise ValueError(f"Unsupported method_id {method_id!r}; expected one of {sorted(MESHING_METHODS)}")

    rdir = Path(run_dir).resolve()
    spec = MESHING_METHODS[method_id]
    method_dir = rdir / spec.output_subdir
    method_dir.mkdir(parents=True, exist_ok=True)

    try:
        safe_mesh = resolve_confined_path(mesh_file, [rdir / "setup" / "mesh"], must_exist=True)
    except PathSecurityError as exc:
        raise ValueError(f"Mesh file must reside inside run_dir/setup/mesh/: {exc}") from exc
    if not safe_mesh.is_file():
        raise ValueError(f"Mesh path is not a regular file: {safe_mesh}")

    quality = evaluate_mesh_quality(quality_metrics, profile=profile)
    if quality["overall_verdict"] in {Verdict.BLOCKED.value, Verdict.FAIL.value}:
        return {
            "status": "rejected",
            "verdict": quality["overall_verdict"],
            "method_id": method_id,
            "quality": quality,
        }

    h5_info: dict[str, Any] | None = None
    if safe_mesh.suffix.lower() == ".h5":
        h5_info = audit_mesh_h5(safe_mesh, declared_unit=coord_unit if coord_unit in {"m", "mm"} else None)
        if h5_info.get("verdict") == Verdict.FAIL.value:
            return {
                "status": "rejected",
                "verdict": Verdict.FAIL.value,
                "method_id": method_id,
                "reason": "h5_audit_failed",
                "quality": quality,
                "h5_audit": h5_info,
            }

    selected_payload = {
        "schema_version": 1,
        "selected_utc": _utc_now(),
        "method_id": method_id,
        "method_spec": asdict(spec),
        "mesh_rel_path": safe_mesh.relative_to(rdir).as_posix(),
        "mesh_sha256": sha256_file(safe_mesh),
        "producer_tool": producer_tool or method_id,
        "mesh_topology": mesh_topology,
        "coord_unit": coord_unit if coord_unit in {"m", "mm"} else "unknown",
        "quality": quality,
        "h5_audit": h5_info,
        "verdict": MECHANICAL_MAX_VERDICT.value,
    }
    selected_path = rdir / "setup" / "mesh" / "selected.json"
    _atomic_write_json(selected_path, selected_payload)

    return {
        "status": "selected",
        "verdict": MECHANICAL_MAX_VERDICT.value,
        "selected_path": str(selected_path),
        "selection": selected_payload,
    }
