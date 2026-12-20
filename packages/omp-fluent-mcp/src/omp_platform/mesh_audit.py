"""Read-only offline HDF5 mesh and BOI auditor (zero Fluent session/license)."""
from __future__ import annotations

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


from omp_platform._primitives import sha256_file as _sha256_file


def _decode_str(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace")
    if hasattr(raw, "item"):
        value = raw.item()
        if isinstance(value, (bytes, bytearray)):
            return bytes(value).decode("utf-8", errors="replace")
        return str(value)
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
        low_map = {str(key).strip().lower(): value for key, value in box.items()}
        parsed: dict[str, float] = {}
        for key in required_axes:
            if key not in low_map:
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"density box {name!r} missing required bound {key!r}.",
                }
            try:
                value = float(low_map[key])
            except (TypeError, ValueError):
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"density box {name!r} bound {key!r} is not numeric: {low_map[key]!r}.",
                }
            if not math.isfinite(value):
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"density box {name!r} bound {key!r} must be finite.",
                }
            parsed[key] = value
        for axis in ("x", "y", "z"):
            if parsed[f"{axis}min"] > parsed[f"{axis}max"]:
                return {
                    "status": "error",
                    "error_code": "invalid_arguments",
                    "message": f"density box {name!r} has {axis}min > {axis}max.",
                }
        cleaned[name.strip()] = parsed
    if reference_box is not None:
        reference = str(reference_box).strip()
        if reference not in cleaned:
            return {
                "status": "error",
                "error_code": "invalid_arguments",
                "message": f"reference_box {reference_box!r} must exist in density_boxes.",
            }
        return cleaned, reference
    return cleaned, None


def audit_mesh_h5(
    mesh_path: str | Path,
    *,
    expected_boundaries: list[str] | None = None,
    density_boxes: dict[str, dict[str, float]] | None = None,
    reference_box: str | None = None,
) -> dict[str, Any]:
    """Audit boundary zones, garbled names, recursive cell types, and BOI density."""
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
    boxes, reference_name = validated_boxes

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
        with h5py.File(path, "r") as handle:
            if "meshes/1" not in handle:
                return {
                    "status": "error",
                    "error_code": "result_parse_failed",
                    "message": f"HDF5 file missing 'meshes/1' group: {path}",
                }
            mesh = handle["meshes/1"]
            face_topology = mesh["faces/zoneTopology"]
            raw_face_names = _decode_str(face_topology["name"][0])
            face_names = (
                [name for name in raw_face_names.split(";") if name]
                if ";" in raw_face_names
                else [raw_face_names]
            )
            zone_types = face_topology["zoneType"][:]
            minimum_ids = face_topology["minId"][:]
            maximum_ids = face_topology["maxId"][:]
            all_face_zone_count = len(face_names)
            boundary_zones: list[dict[str, Any]] = []
            for name, zone_type, minimum, maximum in zip(
                face_names, zone_types, minimum_ids, maximum_ids
            ):
                if int(zone_type) != 2:
                    boundary_zones.append(
                        {
                            "name": str(name),
                            "zone_type": int(zone_type),
                            "faces": int(maximum - minimum + 1),
                            "min_id": int(minimum),
                            "max_id": int(maximum),
                        }
                    )

            cell_topology = mesh["cells/zoneTopology"]
            raw_cell_names = [_decode_str(value) for value in cell_topology["name"][:]]
            if len(raw_cell_names) == 1 and ";" in raw_cell_names[0]:
                cell_zone_names = [name for name in raw_cell_names[0].split(";") if name]
            else:
                cell_zone_names = [name for name in raw_cell_names if name]

            cell_type_counts: dict[str, int] = {}
            total_cells = 0

            def walk_cell_types(group: Any) -> None:
                nonlocal total_cells
                for key in group.keys():
                    obj = group[key]
                    if isinstance(obj, h5py.Dataset):
                        values, counts = np.unique(obj[:], return_counts=True)
                        for value, count in zip(values, counts):
                            label = CELL_TYPE_MAP.get(int(value), str(int(value)))
                            cell_type_counts[label] = cell_type_counts.get(label, 0) + int(count)
                            total_cells += int(count)
                    elif isinstance(obj, h5py.Group):
                        if len(obj.keys()) == 0 and all(
                            attr in obj.attrs for attr in ("elementType", "minId", "maxId")
                        ):
                            etype = int(np.asarray(obj.attrs["elementType"]).ravel()[0])
                            min_id = int(np.asarray(obj.attrs["minId"]).ravel()[0])
                            max_id = int(np.asarray(obj.attrs["maxId"]).ravel()[0])
                            count = max(0, max_id - min_id + 1)
                            label = CELL_TYPE_MAP.get(etype, str(etype))
                            cell_type_counts[label] = cell_type_counts.get(label, 0) + count
                            total_cells += count
                        else:
                            walk_cell_types(obj)

            if "ctype" in mesh["cells"]:
                walk_cell_types(mesh["cells/ctype"])
            cell_type_percentages = {
                key: round(100.0 * value / total_cells, 4) if total_cells else 0.0
                for key, value in cell_type_counts.items()
            }

            candidate_names = [zone["name"] for zone in boundary_zones] + list(cell_zone_names)
            garbled_names = sorted(
                {
                    name
                    for name in candidate_names
                    if "____" in name or "\ufffd" in name
                }
            )

            coordinate_arrays = []
            if "coords" in mesh["nodes"]:
                for key in mesh["nodes/coords"].keys():
                    obj = mesh["nodes/coords"][key]
                    if isinstance(obj, h5py.Dataset):
                        coordinate_arrays.append(obj[:])
            total_nodes = 0
            bbox_m: dict[str, float] | None = None
            density_counts: dict[str, int] = {}
            density_ratios: dict[str, float] = {}
            if coordinate_arrays:
                points = np.vstack(coordinate_arrays)
                total_nodes = int(len(points))
                x = points[:, 0]
                y = points[:, 1] if points.shape[1] >= 2 else np.zeros(total_nodes, dtype=points.dtype)
                z = points[:, 2] if points.shape[1] >= 3 else np.zeros(total_nodes, dtype=points.dtype)
                bbox_m = {
                    "xmin": round(float(x.min()), 6),
                    "xmax": round(float(x.max()), 6),
                    "ymin": round(float(y.min()), 6),
                    "ymax": round(float(y.max()), 6),
                    "zmin": round(float(z.min()), 6),
                    "zmax": round(float(z.max()), 6),
                }
                for box_name, box in boxes.items():
                    mask = (
                        (x >= box["xmin"]) & (x <= box["xmax"])
                        & (y >= box["ymin"]) & (y <= box["ymax"])
                        & (z >= box["zmin"]) & (z <= box["zmax"])
                    )
                    density_counts[box_name] = int(mask.sum())
                if reference_name is not None:
                    denominator = max(float(density_counts[reference_name]), 1.0)
                    for box_name, count in density_counts.items():
                        density_ratios[box_name] = round(float(count) / denominator, 4)
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        return {
            "status": "error",
            "error_code": "result_parse_failed",
            "message": f"Failed to parse HDF5 mesh {path}: {type(exc).__name__}: {exc}",
        }

    boundary_check: dict[str, Any] | None = None
    if expected_boundaries is not None:
        expected = {str(value) for value in expected_boundaries}
        actual = {zone["name"] for zone in boundary_zones}
        boundary_check = {
            "expected": sorted(expected),
            "actual": sorted(actual),
            "matches": expected == actual,
            "missing": sorted(expected - actual),
            "unexpected": sorted(actual - expected),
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
        "density_ratios": density_ratios if reference_name is not None else {},
        "reference_box": reference_name,
    }


__all__ = ["CELL_TYPE_MAP", "audit_mesh_h5"]
