"""Zero-license offline Fluent CFF HDF5 (.cas.h5 / .dat.h5) readers.

Honors verified CFF pitfalls:
- PF-VTK-CFF-2D-SVY: reads 2D SV_Y directly via h5py instead of vtkFLUENTCFFReader
- PF-CFF-FACES-C0-C1-LENGTH: slices face midpoints to len(c1) because boundary faces lack c1 entries
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .cff_pair import read_cell_field


def _require_h5py() -> Any:
    try:
        import h5py  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("h5py is required for offline CFF HDF5 reads.") from exc
    return h5py


def read_cff_sv_y(dat_path: str | Path, *, species_index: int = 0) -> dict[str, Any]:
    """Read SV_Y mass fraction column directly from Fluent .dat.h5 via h5py (zero license).

    Returns honest finite/NaN/Inf counts without converting non-finite values to zero.
    """
    h5py = _require_h5py()
    path = Path(dat_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"CFF data file not found: {path}")

    with h5py.File(path, "r") as hf:
        group = hf['results/1/phase-1/cells/SV_Y']
        col = read_cell_field(group, column=species_index)
        shape = [len(col), *next(iter(group.values())).shape[1:]]

    nan_count = int(np.isnan(col).sum())
    inf_count = int(np.isinf(col).sum())
    finite = col[np.isfinite(col)]
    return {
        "path": str(path),
        "shape": shape,
        "species_index": int(species_index),
        "total_count": int(col.size),
        "finite_count": int(finite.size),
        "nan_count": nan_count,
        "inf_count": inf_count,
        "min": float(finite.min()) if finite.size else None,
        "max": float(finite.max()) if finite.size else None,
        "mean": float(finite.mean()) if finite.size else None,
        "values": col,
    }


def reconstruct_cff_cell_centroids(cas_path: str | Path, *, n_cells: int | None = None) -> np.ndarray:
    """Reconstruct approximate cell centroids (`face_midpoint_average`) from CFF .cas.h5.

    Handles the CFF layout where `faces/c0/1` covers all faces (interior + boundary)
    while `faces/c1/1` covers only interior faces. Fails closed if multiple face
    partitions exist under `meshes/1/faces/c0`.
    """
    h5py = _require_h5py()
    path = Path(cas_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"CFF case file not found: {path}")

    with h5py.File(path, "r") as chf:
        nodes_grp = chf["meshes/1/nodes/coords"]
        node_keys = sorted(nodes_grp.keys())
        if not node_keys:
            raise ValueError(f"No node coordinate datasets found under meshes/1/nodes/coords in {path.name}")
        node_key = node_keys[0]
        coords = np.asarray(nodes_grp[node_key][:], dtype=np.float64)
        dim = int(coords.shape[1])

        c0_grp = chf["meshes/1/faces/c0"]
        if len(c0_grp.keys()) > 1:
            raise NotImplementedError(
                f"Multi-zone CFF face groups under meshes/1/faces/c0 ({sorted(c0_grp.keys())}) are not yet supported."
            )
        c0_ds = c0_grp["1"]
        c0 = np.asarray(c0_ds[:], dtype=np.int64)
        c1_grp = chf["meshes/1/faces/c1"] if "meshes/1/faces/c1" in chf else None
        if c1_grp is not None and "1" in c1_grp:
            c1_ds = c1_grp["1"]
            c1 = np.asarray(c1_ds[:], dtype=np.int64)
            c1_min_id_attr = c1_ds.attrs.get("minId")
            c1_start = int(np.asarray(c1_min_id_attr).reshape(-1)[0]) - 1 if c1_min_id_attr is not None else 0
        else:
            c1 = np.zeros(0, dtype=np.int64)
            c1_start = 0
        nnodes_ds = chf["meshes/1/faces/nodes/1/nnodes"]
        fnodes = np.asarray(chf["meshes/1/faces/nodes/1/nodes"][:], dtype=np.int64) - 1
        nnodes = np.asarray(nnodes_ds[:], dtype=np.int64)

    n_faces = int(c0.shape[0])
    unique_nn = np.unique(nnodes)
    if unique_nn.size == 1:
        k = int(unique_nn[0])
        f_idx = fnodes.reshape(n_faces, k)
        f_mid = np.mean(coords[f_idx], axis=1)
    else:
        # Variable-node polygonal/polyhedral faces
        f_mid = np.empty((n_faces, dim), dtype=np.float64)
        offset = 0
        for i in range(n_faces):
            k = int(nnodes[i])
            f_mid[i] = np.mean(coords[fnodes[offset : offset + k]], axis=0)
            offset += k

    max_c0 = int(c0.max()) if c0.size else 0
    max_c1 = int(c1.max()) if c1.size else 0
    cell_count = int(n_cells) if n_cells is not None else max(max_c0, max_c1)

    c_sum = np.zeros((cell_count, dim), dtype=np.float64)
    c_cnt = np.zeros(cell_count, dtype=np.float64)

    m0 = c0 > 0
    np.add.at(c_sum, c0[m0] - 1, f_mid[m0])
    np.add.at(c_cnt, c0[m0] - 1, 1.0)

    # CFF invariant (PF-CFF-FACES-C0-C1-LENGTH): respect c1 minId when present.
    if c1.size > 0:
        c1_end = c1_start + int(c1.shape[0])
        if c1_start < 0 or c1_end > n_faces:
            raise ValueError(
                f"CFF c1 face index slice [{c1_start}:{c1_end}] out of bounds for n_faces={n_faces} in {path.name}"
            )
        f_mid_c1 = f_mid[c1_start:c1_end]
        m1 = c1 > 0
        np.add.at(c_sum, c1[m1] - 1, f_mid_c1[m1])
        np.add.at(c_cnt, c1[m1] - 1, 1.0)

    # Honest NaN for unreferenced/orphan cells (never fabricate origin [0, 0, 0]).
    has_faces = c_cnt[:, None] > 0.0
    safe_cnt = np.where(has_faces, c_cnt[:, None], 1.0)
    return np.where(has_faces, c_sum / safe_cnt, np.nan)


def load_cff_fields(
    cas_path: str | Path,
    dat_path: str | Path,
    *,
    field_names: Sequence[str] = ("SV_U", "SV_V", "SV_P"),
) -> dict[str, Any]:
    """Load requested cell fields plus reconstructed centroids from CFF .cas.h5/.dat.h5."""
    h5py = _require_h5py()
    dpath = Path(dat_path).resolve()
    if not dpath.is_file():
        raise FileNotFoundError(f"CFF data file not found: {dpath}")

    fields: dict[str, np.ndarray] = {}
    n_cells: int | None = None
    with h5py.File(dpath, "r") as hf:
        grp = hf["results/1/phase-1/cells"]
        for fname in field_names:
            arr = read_cell_field(grp[fname])
            if n_cells is not None and len(arr) != n_cells:
                raise ValueError(f'Inconsistent cell counts for {fname}')
            fields[fname] = arr
            if n_cells is None:
                n_cells = int(arr.shape[0])

    centroids = reconstruct_cff_cell_centroids(cas_path, n_cells=n_cells)
    return {"centroids": centroids, "fields": fields, "n_cells": int(centroids.shape[0])}


def read_cff_face_field_merged(dat_path: str | Path, field_name: str = "SV_FLUX", *,
                               scalar_face_count: int | None = None) -> dict[str, Any]:
    """Read and merge a possibly multi-shard face dataset from Fluent CFF `.dat.h5` (zero license).

    Handles the CFF layout where face fields (e.g. `SV_FLUX`, `SV_WALL_YPLUS`) are split into
    multiple datasets `'1'`, `'2'`, ... with optional `minId`/`maxId` attributes.
    With scalar_face_count, require explicit integer IDs within this mesh and
    one floating value per stored face. Check required zone coverage at the caller.
    Never converts missing entries or non-finite values to zero.
    """
    h5py = _require_h5py()
    dpath = Path(dat_path).resolve()
    if not dpath.is_file():
        raise FileNotFoundError(f"CFF data file not found: {dpath}")

    base = f"results/1/phase-1/faces/{field_name}"
    with h5py.File(dpath, "r") as hf:
        if base not in hf:
            raise KeyError(f"Dataset group {base!r} not found in {dpath.name}")
        grp = hf[base]
        shard_keys = sorted(
            (k for k in grp.keys() if k.isdigit()),
            key=lambda s: int(s),
        )
        if not shard_keys:
            raise KeyError(f"No numeric shards found under {base!r} in {dpath.name}")

        shards: list[tuple[int | None, np.ndarray]] = []
        max_end = 0
        has_ids = True
        for sk in shard_keys:
            ds = grp[sk]
            if scalar_face_count is not None:
                ends = [np.asarray(ds.attrs.get(name)) for name in ("minId", "maxId")]
                if (ds.ndim != 1 or ds.dtype.kind != "f" or ds.size == 0
                        or any(v.size != 1 or v.dtype.kind not in "iu" for v in ends)
                        or not 1 <= int(ends[0].item()) <= int(ends[1].item()) <= scalar_face_count
                        or ds.size != int(ends[1].item()) - int(ends[0].item()) + 1):
                    raise ValueError("invalid_scalar_face_shard:" + field_name)
            arr = np.asarray(ds[:], dtype=np.float64)
            min_attr = ds.attrs.get("minId")
            start = int(np.asarray(min_attr).reshape(-1)[0]) - 1 if min_attr is not None else None
            if start is None:
                has_ids = False
            else:
                max_end = max(max_end, start + int(arr.shape[0]))
            if start is not None and (start < 0 or ('maxId' in ds.attrs and
                    int(np.asarray(ds.attrs['maxId']).item()) != start + len(arr))):
                raise ValueError('Invalid face shard bounds')
            shards.append((start, arr))

    if not has_ids and len(shards) > 1:
        raise ValueError('Cannot order multiple face shards without IDs')
    if has_ids and max_end > 0:
        first = shards[0][1]
        tail_shape = first.shape[1:]
        merged = np.full((max_end, *tail_shape), np.nan, dtype=np.float64)
        cursor = 0
        for start, arr in sorted(shards, key=lambda item: item[0]):
            if start < cursor:
                raise ValueError('Overlapping face shards')
            cursor = start + len(arr)
            merged[start : start + int(arr.shape[0])] = arr
    else:
        merged = np.concatenate([arr for _, arr in shards], axis=0)

    nan_count = int(np.isnan(merged).sum())
    inf_count = int(np.isinf(merged).sum())
    finite = merged[np.isfinite(merged)]
    return {
        "field_name": field_name,
        "shard_keys": shard_keys,
        "has_explicit_ids": has_ids,
        "shape": list(merged.shape),
        "total_count": int(merged.size),
        "finite_count": int(finite.size),
        "nan_count": nan_count,
        "inf_count": inf_count,
        "min": float(finite.min()) if finite.size else None,
        "max": float(finite.max()) if finite.size else None,
        "values": merged,
    }


def read_cff_face_field_slices(
    dat_path: str | Path,
    field_name: str,
    spans: dict[str, slice],
) -> dict[str, np.ndarray]:
    """Memory-safe zone-scoped HDF5 face reader: reads only slices overlapping requested `spans`.

    Avoids materializing multi-million interior face arrays when auditing boundary/interface zones.
    Missing entries remain NaN (never silently zero-filled).
    """
    h5py = _require_h5py()
    dpath = Path(dat_path).resolve()
    if not dpath.is_file():
        raise FileNotFoundError(f"CFF data file not found: {dpath}")
    if not spans:
        return {}

    base = f"results/1/phase-1/faces/{field_name}"
    with h5py.File(dpath, "r") as hf:
        if base not in hf:
            raise KeyError(f"Dataset group {base!r} not found in {dpath.name}")
        grp = hf[base]
        shard_keys = sorted((k for k in grp.keys() if k.isdigit()), key=lambda s: int(s))
        if not shard_keys:
            raise KeyError(f"No numeric shards found under {base!r} in {dpath.name}")

        shard_meta: list[tuple[int, int, str, tuple[int, ...]]] = []
        for sk in shard_keys:
            ds = grp[sk]
            min_attr = ds.attrs.get("minId")
            if min_attr is None:
                raise ValueError("invalid_face_field_layout:explicit_ids_required")
            start = int(np.asarray(min_attr).reshape(-1)[0]) - 1
            length = int(ds.shape[0])
            if start < 0 or ("maxId" in ds.attrs and int(np.asarray(ds.attrs["maxId"]).item()) != start + length):
                raise ValueError("Invalid face shard bounds")
            shard_meta.append((start, start + length, sk, tuple(ds.shape[1:])))

        shard_meta.sort(key=lambda item: item[0])
        cursor = 0
        for s_start, s_end, _, _ in shard_meta:
            if s_start < cursor:
                raise ValueError("Overlapping face shards")
            cursor = s_end

        tail_shape = shard_meta[0][3]
        if any(meta[3] != tail_shape for meta in shard_meta):
            raise ValueError("Inconsistent face shard shapes")
        out: dict[str, np.ndarray] = {}
        for name, sp in spans.items():
            if sp.step not in (None, 1) or sp.start is None or sp.stop is None or sp.start < 0 or sp.stop < sp.start:
                raise ValueError(f"Invalid face span for {name}: {sp!r}")
            buf = np.full((sp.stop - sp.start, *tail_shape), np.nan, dtype=np.float64)
            for s_start, s_end, sk, _ in shard_meta:
                ov_start = max(sp.start, s_start)
                ov_end = min(sp.stop, s_end)
                if ov_start >= ov_end:
                    continue
                ds = grp[sk]
                buf[ov_start - sp.start : ov_end - sp.start] = np.asarray(
                    ds[ov_start - s_start : ov_end - s_start], dtype=np.float64
                )
            out[name] = buf
    return out


def extract_wall_yplus_stats(
    cas_path: str | Path,
    dat_path: str | Path,
    *,
    wall_zone_type: int = 3,
) -> dict[str, Any]:
    """Extract per-wall and global `SV_WALL_YPLUS` statistics with 5 mutually exclusive bands."""
    h5py = _require_h5py()
    cpath = Path(cas_path).resolve()
    if not cpath.is_file():
        raise FileNotFoundError(f"CFF case file not found: {cpath}")

    yp = read_cff_face_field_merged(dat_path, "SV_WALL_YPLUS")
    arr = yp["values"]

    with h5py.File(cpath, "r") as chf:
        fzt = chf["meshes/1/faces/zoneTopology"]
        names_raw = fzt["name"][0]
        names = (names_raw.decode("utf-8", "replace") if isinstance(names_raw, bytes) else str(names_raw)).split(";")
        f_min = np.asarray(fzt["minId"][:], dtype=np.int64)
        f_max = np.asarray(fzt["maxId"][:], dtype=np.int64)
        f_zt = np.asarray(fzt["zoneType"][:], dtype=np.int64)

    def _summarize(vals: np.ndarray) -> dict[str, Any]:
        nan_c = int(np.isnan(vals).sum())
        inf_c = int(np.isinf(vals).sum())
        fin = vals[np.isfinite(vals)]
        if fin.size == 0:
            return {"count": int(vals.size), "finite_count": 0, "nan_count": nan_c, "inf_count": inf_c, "bands": None}
        n = float(fin.size)
        bands = {
            "<1": round(100.0 * float((fin < 1.0).sum()) / n, 2),
            "1-5": round(100.0 * float(((fin >= 1.0) & (fin < 5.0)).sum()) / n, 2),
            "5-30": round(100.0 * float(((fin >= 5.0) & (fin < 30.0)).sum()) / n, 2),
            "30-300": round(100.0 * float(((fin >= 30.0) & (fin < 300.0)).sum()) / n, 2),
            ">=300": round(100.0 * float((fin >= 300.0).sum()) / n, 2),
        }
        return {
            "count": int(vals.size),
            "finite_count": int(fin.size),
            "nan_count": nan_c,
            "inf_count": inf_c,
            "min": round(float(fin.min()), 4),
            "p5": round(float(np.percentile(fin, 5)), 4),
            "median": round(float(np.median(fin)), 4),
            "p95": round(float(np.percentile(fin, 95)), 4),
            "max": round(float(fin.max()), 4),
            "bands_pct": bands,
        }

    wall_chunks: list[np.ndarray] = []
    per_zone: dict[str, Any] = {}
    for name, lo, hi, zt in zip(names, f_min, f_max, f_zt):
        if int(zt) != wall_zone_type:
            continue
        s0, s1 = int(lo) - 1, int(hi)
        if s0 >= arr.shape[0]:
            continue
        sl = arr[s0 : min(s1, arr.shape[0])]
        wall_chunks.append(sl)
        per_zone[name] = _summarize(sl)

    if wall_chunks:
        overall = _summarize(np.concatenate(wall_chunks, axis=0))
        return {
            "field": "SV_WALL_YPLUS",
            "shard_keys": yp["shard_keys"],
            "wall_zone_count": len(per_zone),
            "overall": overall,
            "zones": per_zone,
        }
    return {
        "field": "SV_WALL_YPLUS",
        "shard_keys": yp["shard_keys"],
        "wall_zone_count": 0,
        "overall": None,
        "zones": per_zone,
        "reason": "no_matching_wall_zones",
    }
