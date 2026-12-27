"""Read-only HDF5 mesh audit with honest coord_unit / bbox_raw and physics-parameterized MeshProfile."""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from omp_platform.store.run_store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


@dataclass(frozen=True)
class MeshProfile:
    """Physics- and method-parameterized mesh quality gate thresholds."""

    name: str
    min_orthogonal_quality: float | None = 0.1
    max_skewness: float | None = 0.90
    max_aspect_ratio: float | None = None


MESH_PROFILES: dict[str, MeshProfile] = {
    "internal-steady-rans": MeshProfile(
        name="internal-steady-rans",
        min_orthogonal_quality=0.10,
        max_skewness=0.90,
        max_aspect_ratio=None,
    ),
    "external-aero-bl": MeshProfile(
        name="external-aero-bl",
        min_orthogonal_quality=0.05,
        max_skewness=0.95,
        max_aspect_ratio=None,
    ),
    "cht-solid-fluid": MeshProfile(
        name="cht-solid-fluid",
        min_orthogonal_quality=0.10,
        max_skewness=0.90,
        max_aspect_ratio=None,
    ),
    "laminar-channel": MeshProfile(
        name="laminar-channel",
        min_orthogonal_quality=0.20,
        max_skewness=0.80,
        max_aspect_ratio=100.0,
    ),
    "ftm-dirty-geometry": MeshProfile(
        name="ftm-dirty-geometry",
        min_orthogonal_quality=0.05,
        max_skewness=0.96,
        max_aspect_ratio=None,
    ),
}


def _is_finite(val: Any) -> bool:
    try:
        return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val)
    except OverflowError:
        return False


def verify_mesh_check(check, mesh_sha256, *, dimension, profile):
    """Recompute a native mesh-check gate against the exact mesh bytes."""
    try:
        gate = evaluate_mesh_quality(check["metrics"], profile=profile)
        area = check["native_check"]["minimum_face_area"]
        volume = check["native_check"]["minimum_volume"]
        if (type(dimension) is int and dimension in (2, 3) and check["dimension"] == dimension
                and check["mesh_sha256"] == mesh_sha256 and check["profile"] == profile
                and check["status"] == "ok" and _is_finite(area) and area > 0
                and _is_finite(volume) and volume == check["metrics"]["min_cell_volume"]
                and check["gate"] == gate and check["overall_verdict"] == gate["overall_verdict"]
                and gate["overall_verdict"] == MECHANICAL_MAX_VERDICT.value):
            return gate
    except (AttributeError, KeyError, TypeError):
        pass
    raise ValueError("unqualified_native_grid")


def evaluate_mesh_quality(
    metrics: dict[str, Any],
    *,
    profile: str | MeshProfile = "internal-steady-rans",
) -> dict[str, Any]:
    """Evaluate mesh quality metrics against a physics-parameterized MeshProfile."""
    prof = MESH_PROFILES[profile] if isinstance(profile, str) else profile
    checks: list[dict[str, Any]] = []

    # A missing reading is not zero. Never emit NaN or Inf in an audit receipt.
    volume = metrics.get('min_cell_volume')
    if volume is None:
        checks.append(dict(metric='min_cell_volume', verdict=Verdict.UNKNOWN.value, reason='missing_volume'))
    elif not _is_finite(volume):
        checks.append(dict(metric='min_cell_volume', observed=None, verdict=Verdict.BLOCKED.value,
                           reason='non_finite_cell_volume'))
    elif volume <= 0:
        checks.append(dict(metric='min_cell_volume', observed=volume, verdict=Verdict.BLOCKED.value,
                           reason='negative_or_zero_cell_volume'))
    else:
        checks.append(dict(metric='min_cell_volume', observed=volume, verdict=MECHANICAL_MAX_VERDICT.value))

    for metric in ('min_orthogonal_quality', 'max_skewness', 'max_aspect_ratio'):
        limit = getattr(prof, metric)
        value = metrics.get(metric)
        if limit is None:
            checks.append(dict(metric=metric, verdict=Verdict.NOT_APPLICABLE.value))
            continue
        if not _is_finite(value):
            checks.append(dict(metric=metric, observed=None, threshold=limit, verdict=Verdict.UNKNOWN.value,
                               reason='missing_metric' if value is None else 'invalid_metric'))
            continue
        valid = value >= 1 if metric == 'max_aspect_ratio' else 0 <= value <= 1
        if not valid:
            checks.append(dict(metric=metric, observed=value, threshold=limit, verdict=Verdict.UNKNOWN.value,
                               reason='out_of_range'))
            continue
        ok = value >= limit if metric == 'min_orthogonal_quality' else value <= limit
        checks.append(dict(metric=metric, observed=value, threshold=limit,
                           verdict=MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value))

    verdicts = [c["verdict"] for c in checks]
    if Verdict.BLOCKED.value in verdicts:
        overall = Verdict.BLOCKED
    elif Verdict.FAIL.value in verdicts:
        overall = Verdict.FAIL
    elif Verdict.UNKNOWN.value in verdicts:
        overall = Verdict.UNKNOWN
    elif MECHANICAL_MAX_VERDICT.value in verdicts:
        overall = MECHANICAL_MAX_VERDICT
    else:
        overall = Verdict.NOT_APPLICABLE

    return {
        "profile": prof.name,
        "overall_verdict": overall.value,
        "missing_metrics": [c['metric'] for c in checks if c.get('reason') in ('missing_volume', 'missing_metric')],
        "invalid_metrics": [c['metric'] for c in checks if c.get('reason') in
                            ('invalid_metric', 'out_of_range', 'non_finite_cell_volume')],
        "checks": checks,
    }


def _compute_bbox_from_coords(coords_list: list[Any], coord_unit: str) -> dict[str, Any]:
    import numpy as np

    mins = np.array([math.inf, math.inf, math.inf], dtype=np.float64)
    maxs = np.array([-math.inf, -math.inf, -math.inf], dtype=np.float64)
    node_count = 0
    non_finite_coord_count = 0

    for arr in coords_list:
        a = np.asarray(arr, dtype=np.float64)
        if a.ndim != 2 or a.shape[1] not in (2, 3) or a.shape[0] == 0:
            continue
        node_count += int(a.shape[0])
        bad_count = int((~np.isfinite(a)).sum())
        if bad_count > 0:
            non_finite_coord_count += bad_count
            continue
        dims = a.shape[1]
        mins[:dims] = np.minimum(mins[:dims], np.min(a, axis=0))
        maxs[:dims] = np.maximum(maxs[:dims], np.max(a, axis=0))
        if dims == 2:
            mins[2] = min(mins[2], 0.0)
            maxs[2] = max(maxs[2], 0.0)

    if node_count == 0 or non_finite_coord_count > 0 or not all(math.isfinite(x) for x in (*mins.tolist(), *maxs.tolist())):
        return {
            "node_count": node_count if non_finite_coord_count > 0 else 0,
            "non_finite_coord_count": non_finite_coord_count,
            "coord_unit": coord_unit,
            "bbox_raw": None,
            "bbox_m": None,
        }

    bbox_raw = {
        "min": [float(v) for v in mins.tolist()],
        "max": [float(v) for v in maxs.tolist()],
        "extent": [float(maxs[i] - mins[i]) for i in range(3)],
    }

    bbox_m: dict[str, Any] | None = None
    if coord_unit == "m":
        bbox_m = bbox_raw
    elif coord_unit == "mm":
        scale = 1e-3
        bbox_m = {
            "min": [v * scale for v in bbox_raw["min"]],
            "max": [v * scale for v in bbox_raw["max"]],
            "extent": [v * scale for v in bbox_raw["extent"]],
        }

    return {
        "node_count": node_count,
        "non_finite_coord_count": 0,
        "coord_unit": coord_unit,
        "bbox_raw": bbox_raw,
        "bbox_m": bbox_m,
    }


def _coordinate_unit(attrs, declared_unit):
    units = {declared_unit} if declared_unit in ("m", "mm") else set()
    for key in ("coord_unit", "length_unit"):
        raw = attrs.get(key)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        if isinstance(raw, str) and raw.strip().lower() in ("m", "mm"):
            units.add(raw.strip().lower())
    if len(units) > 1:
        raise ValueError("source.coord_unit conflicts with HDF5 coordinate metadata")
    return next(iter(units), "unknown")


def check_coordinate_metadata(path: Path, declared_unit: str) -> None:
    """Read only the root attributes, without materializing coordinates during freeze."""
    import h5py
    if h5py.is_hdf5(path):
        with h5py.File(path, "r") as hf:
            _coordinate_unit(hf.attrs, declared_unit)


def audit_mesh_h5(
    h5_path: str | Path,
    *,
    declared_unit: str | None = None,
) -> dict[str, Any]:
    """Read-only HDF5 mesh audit enforcing honest `bbox_raw` and `coord_unit` semantics."""
    path = Path(h5_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Mesh HDF5 file not found: {path}")

    coord_unit = declared_unit if declared_unit in {"m", "mm"} else "unknown"
    digest = sha256_file(path)

    try:
        import h5py  # type: ignore[import-not-found]
    except ImportError:
        return {
            "status": "unavailable",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "h5py_not_installed",
            "path_name": path.name,
            "sha256": digest,
            "coord_unit": coord_unit,
            "bbox_raw": None,
            "bbox_m": None,
            "garbled_zones": [],
            "pitfalls": [],
        }

    coords_list: list[Any] = []
    zone_names: list[str] = []

    with h5py.File(path, "r") as hf:
        coord_unit = _coordinate_unit(hf.attrs, coord_unit)

        def _visit(name: str, obj: Any) -> None:
            if isinstance(obj, h5py.Dataset):
                lower = name.lower()
                if "coords" in lower and obj.ndim == 2 and obj.shape[1] in (2, 3):
                    coords_list.append(obj[...])
                elif "zone" in lower and obj.dtype.kind in ("S", "U", "O"):
                    raw_items = obj[...].reshape(-1).tolist()
                    for item in raw_items:
                        text = item.decode("utf-8", errors="replace") if isinstance(item, bytes) else str(item)
                        if text:
                            zone_names.append(text)

        hf.visititems(_visit)

    bbox_info = _compute_bbox_from_coords(coords_list, coord_unit)
    non_finite_coord_count = int(bbox_info.get("non_finite_coord_count", 0))
    garbled_zones = sorted({z for z in zone_names if "____" in z})
    pitfalls: list[str] = []
    if garbled_zones:
        pitfalls.append("PF-MESH-GARBLED-ZONE")
    if non_finite_coord_count > 0:
        pitfalls.append("PF-MESH-NONFINITE-COORDS")

    if garbled_zones or non_finite_coord_count > 0:
        verdict = Verdict.FAIL
    elif bbox_info["bbox_raw"] is None:
        verdict = Verdict.UNKNOWN
    else:
        verdict = MECHANICAL_MAX_VERDICT

    result: dict[str, Any] = {
        "status": "ok",
        "verdict": verdict.value,
        "path_name": path.name,
        "sha256": digest,
        "node_count": bbox_info["node_count"],
        "non_finite_coord_count": non_finite_coord_count,
        "coord_unit": bbox_info["coord_unit"],
        "bbox_raw": bbox_info["bbox_raw"],
        "bbox_m": bbox_info["bbox_m"],
        "zone_names": sorted(set(zone_names)),
        "garbled_zones": garbled_zones,
        "pitfalls": pitfalls,
    }
    if non_finite_coord_count > 0:
        result["reason"] = "non_finite_coordinates_detected"
    return result
