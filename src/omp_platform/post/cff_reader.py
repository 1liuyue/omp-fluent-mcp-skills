"""Zero-license offline Fluent CFF HDF5 (.cas.h5 / .dat.h5) readers.

Honors verified CFF pitfalls:
- PF-VTK-CFF-2D-SVY: reads 2D SV_Y directly via h5py instead of vtkFLUENTCFFReader
- PF-CFF-FACES-C0-C1-LENGTH: slices face midpoints to len(c1) because boundary faces lack c1 entries
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import numpy as np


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
        ds_path = "results/1/phase-1/cells/SV_Y/1"
        if ds_path not in hf:
            raise KeyError(f"Dataset {ds_path!r} not found in {path.name}")
        raw = np.asarray(hf[ds_path][:], dtype=np.float64)

    shape = list(raw.shape)
    if raw.ndim == 2:
        if not (0 <= species_index < raw.shape[1]):
            raise IndexError(f"species_index={species_index} out of range for SV_Y shape {shape}")
        col = raw[:, species_index]
    elif raw.ndim == 1:
        if species_index != 0:
            raise IndexError(f"species_index={species_index} invalid for 1D SV_Y shape {shape}")
        col = raw
    else:
        raise ValueError(f"Unexpected SV_Y array rank: {shape}")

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
        node_key = sorted(nodes_grp.keys())[0]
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
        f_mid_c1 = f_mid[c1_start:c1_end]
        m1 = c1 > 0
        np.add.at(c_sum, c1[m1] - 1, f_mid_c1[m1])
        np.add.at(c_cnt, c1[m1] - 1, 1.0)

    return c_sum / np.maximum(c_cnt[:, None], 1.0)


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
            key = f"{fname}/1"
            if key not in grp:
                raise KeyError(f"Field {fname!r} not found under results/1/phase-1/cells/ in {dpath.name}")
            arr = np.asarray(grp[key][:], dtype=np.float64)
            fields[fname] = arr
            if n_cells is None:
                n_cells = int(arr.shape[0])

    centroids = reconstruct_cff_cell_centroids(cas_path, n_cells=n_cells)
    return {"centroids": centroids, "fields": fields, "n_cells": int(centroids.shape[0])}
