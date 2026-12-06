"""Read-only offline HDF5 (.msh.h5 / .cas.h5) mesh & BOI auditor (zero Fluent session/license)."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

CELL_TYPE_MAP: dict[int, str] = {
    0: "mixed",
    1: "tri",
    2: "tet",
    3: "quad",
    4: "hex",
    5: "pyramid",
    6: "wedge/prism",
    7: "poly",
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _decode_str(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace")
    if hasattr(raw, "item"):
        val = raw.item()
        if isinstance(val, (bytes, bytearray)):
            return bytes(val).decode("utf-8", errors="replace")
        return str(val)
    return str(raw)


def _validate_density_boxes(
    density_boxes: dict[str, dict[str, float]] | None,
    reference_box: str | None,
) -> tuple[dict[str, dict[str, float]], str | None] | dict[str, Any]:
    if density_boxes is None:
        if reference_box is not None:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": "reference_box requires density_boxes to be provided.",
            }
        return {}, None
    if not isinstance(density_boxes, dict):
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "density_boxes must be a mapping of box_name -> {xmin,xmax,ymin,ymax,zmin,zmax}.",
        }
    cleaned: dict[str, dict[str, float]] = {}
    required_axes = ("xmin", "xmax", "ymin", "ymax", "zmin", "zmax")
    for name, box in density_boxes.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(box, dict):
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": f"Invalid density box entry {name!r}.",
            }
        low_map = {str(k).strip().lower(): v for k, v in box.items()}
        parsed: dict[str, float] = {}
        for key in required_axes:
            if key not in low_map:
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"density box {name!r} missing required bound {key!r}.",
                }
            try:
                val = float(low_map[key])
            except (TypeError, ValueError):
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"density box {name!r} bound {key!r} is not numeric: {low_map[key]!r}.",
                }
            if not math.isfinite(val):
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"density box {name!r} bound {key!r} must be finite.",
                }
            parsed[key] = val
        for ax in ("x", "y", "z"):
            if parsed[f"{ax}min"] > parsed[f"{ax}max"]:
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"density box {name!r} has {ax}min > {ax}max.",
                }
        cleaned[name.strip()] = parsed
    if reference_box is not None:
        ref = str(reference_box).strip()
        if ref not in cleaned:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": f"reference_box {reference_box!r} must exist in density_boxes.",
            }
        return cleaned, ref
    return cleaned, None


def audit_mesh_h5(
    mesh_path: str | Path,
    *,
    expected_boundaries: list[str] | None = None,
    density_boxes: dict[str, dict[str, float]] | None = None,
    reference_box: str | None = None,
) -> dict[str, Any]:
    """Read-only HDF5 audit of boundary zones, garbled names, recursive cell types, and BOI density."""
    if not mesh_path:
        return {
            "status": "error",
            "error_code": "input_missing",
            "message": "mesh_path is required.",
        }
    path = Path(mesh_path).expanduser().resolve()
    if not path.is_file() or path.stat().st_size <= 0:
        return {
            "status": "error",
            "error_code": "input_missing",
            "message": f"Mesh file does not exist or is empty: {path}",
        }

    validated_boxes = _validate_density_boxes(density_boxes, reference_box)
    if isinstance(validated_boxes, dict):
        return validated_boxes
    boxes, ref_name = validated_boxes

    try:
        import h5py
        import numpy as np
    except Exception as exc:  # pragma: no cover - environment dependency guard
        return {
            "status": "error",
            "error_code": "environment_not_configured",
            "message": f"h5py/numpy unavailable for offline HDF5 mesh audit: {type(exc).__name__}: {exc}",
        }

    try:
        with h5py.File(path, "r") as f:
            if "meshes/1" not in f:
                return {
                    "status": "error",
                    "error_code": "result_parse_failed",
                    "message": f"HDF5 file missing 'meshes/1' group: {path}",
                }
            m1 = f["meshes/1"]

            # 1. Boundary & face zones
            fz = m1["faces/zoneTopology"]
            raw_face_names = _decode_str(fz["name"][0])
            face_names = [s for s in raw_face_names.split(";") if s] if ";" in raw_face_names else [raw_face_names]
            ztypes = fz["zoneType"][:]
            minid = fz["minId"][:]
            maxid = fz["maxId"][:]
            all_face_zone_count = len(face_names)
            boundary_zones: list[dict[str, Any]] = []
            for nm, zt, a, b in zip(face_names, ztypes, minid, maxid):
                if int(zt) != 2:  # exclude interior zoneType == 2
                    boundary_zones.append({
                        "name": str(nm),
                        "zone_type": int(zt),
                        "faces": int(b - a + 1),
                        "min_id": int(a),
                        "max_id": int(b),
                    })

            # 2. Cell zone names
            cz = m1["cells/zoneTopology"]
            cz_names_raw = [_decode_str(x) for x in cz["name"][:]]
            if len(cz_names_raw) == 1 and ";" in cz_names_raw[0]:
                cell_zone_names = [s for s in cz_names_raw[0].split(";") if s]
            else:
                cell_zone_names = [s for s in cz_names_raw if s]

            # 3. Recursive ctype traversal (handles both 1-level and 2-level meshes/1/cells/ctype/1/cell-types)
            cell_type_counts: dict[str, int] = {}
            total_cells = 0

            def _walk_ctype(grp: Any) -> None:
                nonlocal total_cells
                for k in grp.keys():
                    obj = grp[k]
                    if isinstance(obj, h5py.Dataset):
                        vals, cnts = np.unique(obj[:], return_counts=True)
                        for v, c in zip(vals, cnts):
                            lbl = CELL_TYPE_MAP.get(int(v), str(int(v)))
                            cell_type_counts[lbl] = cell_type_counts.get(lbl, 0) + int(c)
                            total_cells += int(c)
                    elif isinstance(obj, h5py.Group):
                        _walk_ctype(obj)

            if "ctype" in m1["cells"]:
                _walk_ctype(m1["cells/ctype"])

            cell_type_percentages = {
                k: round(100.0 * v / total_cells, 4) if total_cells else 0.0
                for k, v in cell_type_counts.items()
            }

            # 4. Garbled CAD name detection ('____' or Unicode replacement U+FFFD)
            candidate_names = [z["name"] for z in boundary_zones] + list(cell_zone_names)
            garbled_names = sorted({
                nm for nm in candidate_names
                if "____" in nm or "\ufffd" in nm
            })

            # 5. Nodes bbox + spatial BOI density boxes
            coord_arrays = []
            if "coords" in m1["nodes"]:
                coords_grp = m1["nodes/coords"]
                for k in coords_grp.keys():
                    obj = coords_grp[k]
                    if isinstance(obj, h5py.Dataset):
                        coord_arrays.append(obj[:])
            total_nodes = 0
            bbox_m: dict[str, float] | None = None
            density_counts: dict[str, int] = {}
            density_ratios: dict[str, float] = {}
            if coord_arrays:
                pts = np.vstack(coord_arrays)
                total_nodes = int(len(pts))
                x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
                bbox_m = {
                    "xmin": round(float(x.min()), 6),
                    "xmax": round(float(x.max()), 6),
                    "ymin": round(float(y.min()), 6),
                    "ymax": round(float(y.max()), 6),
                    "zmin": round(float(z.min()), 6),
                    "zmax": round(float(z.max()), 6),
                }
                for bname, b in boxes.items():
                    mask = (
                        (x >= b["xmin"]) & (x <= b["xmax"])
                        & (y >= b["ymin"]) & (y <= b["ymax"])
                        & (z >= b["zmin"]) & (z <= b["zmax"])
                    )
                    density_counts[bname] = int(mask.sum())
                if ref_name is not None:
                    denom = max(float(density_counts[ref_name]), 1.0)
                    for bname, cnt in density_counts.items():
                        density_ratios[bname] = round(float(cnt) / denom, 4)

    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        return {
            "status": "error",
            "error_code": "result_parse_failed",
            "message": f"Failed to parse HDF5 mesh {path}: {type(exc).__name__}: {exc}",
        }

    boundary_check: dict[str, Any] | None = None
    if expected_boundaries is not None:
        exp_set = {str(x) for x in expected_boundaries}
        act_set = {z["name"] for z in boundary_zones}
        boundary_check = {
            "expected": sorted(exp_set),
            "actual": sorted(act_set),
            "matches": exp_set == act_set,
            "missing": sorted(exp_set - act_set),
            "unexpected": sorted(act_set - exp_set),
        }

    return {
        "status": "ok",
        "path": str(path),
        "size_bytes": int(path.stat().st_size),
        "sha256": _sha256_file(path),
        "boundary_zone_count": len(boundary_zones),
        "boundary_zones": boundary_zones,
        "all_face_zone_count": all_face_zone_count,
        "boundary_check": boundary_check,
        "cell_zone_names": cell_zone_names,
        "has_garbled_names": bool(garbled_names),
        "garbled_names": garbled_names,
        "total_cells": int(total_cells),
        "cell_type_counts": cell_type_counts,
        "cell_type_percentages": cell_type_percentages,
        "total_nodes": total_nodes,
        "bbox_m": bbox_m,
        "density_boxes": density_counts if boxes else {},
        "density_ratios": density_ratios if ref_name is not None else {},
        "reference_box": ref_name,
    }


async def audit_mesh_h5_tool(
    backend: Any,
    *,
    mesh_path: str,
    expected_boundaries: list[str] | None = None,
    density_boxes: dict[str, dict[str, float]] | None = None,
    reference_box: str | None = None,
) -> dict[str, Any]:
    """Async MCP wrapper around :func:`audit_mesh_h5` (no Fluent session required)."""
    del backend
    return audit_mesh_h5(
        mesh_path,
        expected_boundaries=expected_boundaries,
        density_boxes=density_boxes,
        reference_box=reference_box,
    )


__all__ = ["CELL_TYPE_MAP", "audit_mesh_h5", "audit_mesh_h5_tool"]
