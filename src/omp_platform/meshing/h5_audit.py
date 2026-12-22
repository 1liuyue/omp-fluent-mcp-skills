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
}


def _is_finite(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def evaluate_mesh_quality(
    metrics: dict[str, Any],
    *,
    profile: str | MeshProfile = "internal-steady-rans",
) -> dict[str, Any]:
    """Evaluate mesh quality metrics against a physics-parameterized MeshProfile."""
    prof = MESH_PROFILES[profile] if isinstance(profile, str) else profile
    checks: list[dict[str, Any]] = []

    # 1. Negative / zero cell volume hard boundary
    min_vol = metrics.get("min_cell_volume")
    if min_vol is None:
        checks.append(dict(metric='min_cell_volume',verdict=Verdict.UNKNOWN.value,reason='missing_volume'))
    else:
        if not _is_finite(min_vol):
            checks.append(
                {
                    "metric": "min_cell_volume",
                    "observed": min_vol,
                    "verdict": Verdict.BLOCKED.value,
                    "reason": "non_finite_cell_volume",
                }
            )
        elif float(min_vol) <= 0.0:
            checks.append(
                {
                    "metric": "min_cell_volume",
                    "observed": float(min_vol),
                    "verdict": Verdict.BLOCKED.value,
                    "reason": "negative_or_zero_cell_volume",
                }
            )
        else:
            checks.append(
                {
                    "metric": "min_cell_volume",
                    "observed": float(min_vol),
                    "verdict": MECHANICAL_MAX_VERDICT.value,
                }
            )

    # 2. Minimum orthogonal quality
    if prof.min_orthogonal_quality is None:
        checks.append(
            {
                "metric": "min_orthogonal_quality",
                "verdict": Verdict.NOT_APPLICABLE.value,
            }
        )
    else:
        obs_oq = metrics.get("min_orthogonal_quality")
        if not _is_finite(obs_oq):
            checks.append(
                {
                    "metric": "min_orthogonal_quality",
                    "observed": obs_oq,
                    "threshold": prof.min_orthogonal_quality,
                    "verdict": Verdict.UNKNOWN.value,
                }
            )
        else:
            ok = float(obs_oq) >= prof.min_orthogonal_quality
            checks.append(
                {
                    "metric": "min_orthogonal_quality",
                    "observed": float(obs_oq),
                    "threshold": prof.min_orthogonal_quality,
                    "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                }
            )

    # 3. Maximum skewness
    if prof.max_skewness is None:
        checks.append(
            {
                "metric": "max_skewness",
                "verdict": Verdict.NOT_APPLICABLE.value,
            }
        )
    else:
        obs_skew = metrics.get("max_skewness")
        if not _is_finite(obs_skew):
            checks.append(
                {
                    "metric": "max_skewness",
                    "observed": obs_skew,
                    "threshold": prof.max_skewness,
                    "verdict": Verdict.UNKNOWN.value,
                }
            )
        else:
            ok = float(obs_skew) <= prof.max_skewness
            checks.append(
                {
                    "metric": "max_skewness",
                    "observed": float(obs_skew),
                    "threshold": prof.max_skewness,
                    "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                }
            )

    # 4. Maximum aspect ratio (optional per profile)
    if prof.max_aspect_ratio is None:
        checks.append(
            {
                "metric": "max_aspect_ratio",
                "verdict": Verdict.NOT_APPLICABLE.value,
            }
        )
    else:
        obs_ar = metrics.get("max_aspect_ratio")
        if not _is_finite(obs_ar):
            checks.append(
                {
                    "metric": "max_aspect_ratio",
                    "observed": obs_ar,
                    "threshold": prof.max_aspect_ratio,
                    "verdict": Verdict.UNKNOWN.value,
                }
            )
        else:
            ok = float(obs_ar) <= prof.max_aspect_ratio
            checks.append(
                {
                    "metric": "max_aspect_ratio",
                    "observed": float(obs_ar),
                    "threshold": prof.max_aspect_ratio,
                    "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                }
            )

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
        "checks": checks,
    }


def _compute_bbox_from_coords(coords_list: list[Any], coord_unit: str) -> dict[str, Any]:
    import numpy as np

    mins = np.array([math.inf, math.inf, math.inf], dtype=np.float64)
    maxs = np.array([-math.inf, -math.inf, -math.inf], dtype=np.float64)
    node_count = 0

    for arr in coords_list:
        a = np.asarray(arr, dtype=np.float64)
        if a.ndim != 2 or a.shape[1] not in (2, 3) or a.shape[0] == 0:
            continue
        node_count += int(a.shape[0])
        dims = a.shape[1]
        mins[:dims] = np.minimum(mins[:dims], np.nanmin(a, axis=0))
        maxs[:dims] = np.maximum(maxs[:dims], np.nanmax(a, axis=0))
        if dims == 2:
            mins[2] = min(mins[2], 0.0)
            maxs[2] = max(maxs[2], 0.0)

    if node_count == 0 or not all(math.isfinite(x) for x in (*mins.tolist(), *maxs.tolist())):
        return {
            "node_count": 0,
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
        "coord_unit": coord_unit,
        "bbox_raw": bbox_raw,
        "bbox_m": bbox_m,
    }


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
        # Check for unit metadata if caller did not explicitly verify it
        if coord_unit == "unknown":
            raw_unit = hf.attrs.get("coord_unit") or hf.attrs.get("length_unit")
            if isinstance(raw_unit, bytes):
                raw_unit = raw_unit.decode("utf-8", errors="ignore")
            if raw_unit in {"m", "mm"}:
                coord_unit = str(raw_unit)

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
    garbled_zones = sorted({z for z in zone_names if "____" in z})
    pitfalls: list[str] = []
    if garbled_zones:
        pitfalls.append("PF-MESH-GARBLED-ZONE")

    if garbled_zones:
        verdict = Verdict.FAIL
    elif bbox_info["bbox_raw"] is None:
        verdict = Verdict.UNKNOWN
    else:
        verdict = MECHANICAL_MAX_VERDICT

    return {
        "status": "ok",
        "verdict": verdict.value,
        "path_name": path.name,
        "sha256": digest,
        "node_count": bbox_info["node_count"],
        "coord_unit": bbox_info["coord_unit"],
        "bbox_raw": bbox_info["bbox_raw"],
        "bbox_m": bbox_info["bbox_m"],
        "zone_names": sorted(set(zone_names)),
        "garbled_zones": garbled_zones,
        "pitfalls": pitfalls,
    }
