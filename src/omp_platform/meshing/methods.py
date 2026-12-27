"""Three orthogonal meshing methods registry, selection manifest, and external mesh registration."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from omp_platform.meshing.h5_audit import audit_mesh_h5, evaluate_mesh_quality, verify_mesh_check
from omp_platform.security import (
    PathSecurityError,
    atomic_write_json as _atomic_write_json,
    resolve_confined_path,
)
from omp_platform.store import sha256_file
from omp_platform.utils import utc_now_iso as _utc_now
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
        title="Fluent Meshing Workflow (Watertight Geometry / Fault-Tolerant Meshing)",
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


def select_meshing_method(
    run_dir: str | Path,
    *,
    method_id: str,
    mesh_file: str | Path,
    quality_metrics: dict[str, Any],
    native_receipt: str | Path | None = None,
    native_sha256: str | None = None,
    dimension: int = 3,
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

    rdir = Path(run_dir).resolve(strict=True)
    if "inputs" in (part.lower() for part in rdir.parts):
        raise ValueError("read_only_inputs")
    spec = MESHING_METHODS[method_id]
    try:
        method_dir = resolve_confined_path(rdir / spec.output_subdir, [rdir], must_exist=True)
        safe_mesh = resolve_confined_path(mesh_file, [rdir / "setup" / "mesh"], must_exist=True)
    except PathSecurityError as exc:
        raise ValueError(f"Mesh file must reside inside run_dir/setup/mesh/: {exc}") from exc
    if not safe_mesh.is_file():
        raise ValueError(f"Mesh path is not a regular file: {safe_mesh}")

    quality = evaluate_mesh_quality(quality_metrics, profile=profile)
    if quality['overall_verdict'] != MECHANICAL_MAX_VERDICT.value:
        return {
            "status": "rejected",
            "verdict": quality["overall_verdict"],
            "method_id": method_id,
            "quality": quality,
        }

    if not safe_mesh.is_relative_to(method_dir) or coord_unit not in {'m','mm'}:
        raise ValueError('Mesh route or units not confirmed')
    if method_id=='external-mesh-import' and (not producer_tool or not mesh_topology):
        raise ValueError('External mesh provenance required')
    # The standalone selector is advisory. A selection never grants L2 access.
    digest = sha256_file(safe_mesh)
    if native_receipt is None or not native_sha256:
        return dict(status="rejected", verdict=Verdict.UNKNOWN.value, method_id=method_id,
                    reason="missing_native_receipt")
    from ..tx.spec_compiler import _unique_fields
    receipt = resolve_confined_path(native_receipt, [method_dir], must_exist=True)
    raw = receipt.read_bytes()
    if hashlib.sha256(raw).hexdigest() != native_sha256:
        raise ValueError("native_receipt_hash_mismatch")
    check = json.loads(raw, object_pairs_hook=_unique_fields)
    verify_mesh_check(check, digest, dimension=dimension, profile=profile)
    if check["metrics"] != quality_metrics:
        raise ValueError("native_metrics_mismatch")
    h5_info: dict[str, Any] | None = None
    if safe_mesh.suffix.lower() == ".h5":
        h5_info = audit_mesh_h5(safe_mesh, declared_unit=coord_unit if coord_unit in {"m", "mm"} else None)
        if h5_info.get('verdict') != MECHANICAL_MAX_VERDICT.value:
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
        "mesh_sha256": digest,
        "native_receipt": receipt.relative_to(rdir).as_posix(),
        "native_sha256": native_sha256,
        "dimension": dimension,
        "producer_tool": producer_tool or method_id,
        "mesh_topology": mesh_topology,
        "coord_unit": coord_unit if coord_unit in {"m", "mm"} else "unknown",
        "quality": quality,
        "h5_audit": h5_info,
        "verdict": MECHANICAL_MAX_VERDICT.value,
    }
    selected_path = resolve_confined_path(rdir / "setup" / "mesh" / "selected.json", [rdir])
    if sha256_file(safe_mesh) != digest or sha256_file(receipt) != native_sha256:
        raise ValueError("selection_evidence_changed")
    _atomic_write_json(selected_path, selected_payload)

    return {
        "status": "selected",
        "verdict": MECHANICAL_MAX_VERDICT.value,
        "selected_path": str(selected_path),
        "selection": selected_payload,
    }


def _is_positive_finite(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0.0
    )


def validate_mesh_unit_config(
    *,
    declared_unit: str,
    min_size: float | None = None,
    max_size: float | None = None,
    first_layer_height: float | None = None,
    bbox_span: float | None = None,
    scale_on_read_mesh: bool = False,
) -> dict[str, Any]:
    """Validate meshing unit/size parameters to catch mm-vs-m and double-scaling traps.

    Strictly universal: operates only on declared lengths and unit strings without
    hardcoding any geometry dimensions or case names.
    """
    unit = str(declared_unit).strip().lower()
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    if unit not in {"m", "mm"}:
        errors.append(
            {
                "code": "invalid_coord_unit",
                "message": f"declared_unit must be 'm' or 'mm', got {declared_unit!r}",
            }
        )

    for field_name, val in (
        ("min_size", min_size),
        ("max_size", max_size),
        ("first_layer_height", first_layer_height),
        ("bbox_span", bbox_span),
    ):
        if val is not None and not _is_positive_finite(val):
            errors.append(
                {
                    "code": f"invalid_{field_name}",
                    "message": f"{field_name} must be a positive finite number, got {val!r}",
                }
            )

    if (
        min_size is not None
        and max_size is not None
        and _is_positive_finite(min_size)
        and _is_positive_finite(max_size)
        and float(min_size) > float(max_size)
    ):
        errors.append(
            {
                "code": "min_size_exceeds_max_size",
                "message": f"min_size ({min_size}) must not exceed max_size ({max_size})",
            }
        )

    if unit == "mm":
        if min_size is not None and _is_positive_finite(min_size) and float(min_size) < 0.05:
            warnings.append(
                {
                    "code": "suspected_meter_value_in_mm_mode",
                    "message": (
                        f"min_size={min_size} in 'mm' mode is < 0.05 mm (50 um); "
                        "verify you did not pass a value in meters."
                    ),
                }
            )
        if scale_on_read_mesh:
            warnings.append(
                {
                    "code": "double_scale_risk_on_solver_read_mesh",
                    "message": (
                        "declared_unit='mm' with scale_on_read_mesh=True risks double scaling "
                        "if Fluent Solver auto-converts mm->m during read_mesh."
                    ),
                }
            )

    if bbox_span is not None and _is_positive_finite(bbox_span):
        span = float(bbox_span)
        if max_size is not None and _is_positive_finite(max_size) and float(max_size) > span:
            warnings.append(
                {
                    "code": "max_size_exceeds_bbox_span",
                    "message": f"max_size ({max_size}) exceeds bbox_span ({span}).",
                }
            )
        if min_size is not None and _is_positive_finite(min_size) and float(min_size) / span < 1e-6:
            warnings.append(
                {
                    "code": "min_size_extremely_small_vs_bbox",
                    "message": (
                        f"min_size / bbox_span = {float(min_size) / span:.2e} (< 1e-6); "
                        "verify mesh size unit consistency."
                    ),
                }
            )

    status = "blocked" if errors else ("warning" if warnings else "ok")
    return {
        "status": status,
        "declared_unit": unit,
        "errors": errors,
        "warnings": warnings,
    }
