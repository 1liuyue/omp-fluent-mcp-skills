"""Offline Fluent zone headers and CFF zone topology."""
from __future__ import annotations

from pathlib import Path
import re

from omp_platform.meshing.h5_audit import audit_mesh_h5
from omp_platform.store import sha256_file

from .synthesizer import TopologyManifest, input_reference


_CELL = {1: "fluid", 17: "solid"}
_FACE = {
    2: "interior", 3: "wall", 4: "pressure-inlet", 5: "pressure-outlet", 7: "symmetry",
    8: "periodic-shadow", 9: "pressure-far-field", 10: "velocity-inlet", 12: "periodic",
    14: "fan", 20: "mass-flow-inlet", 24: "interface", 31: "porous-jump", 36: "outflow", 37: "axis",
}


def _add(zones, name, kind):
    if not isinstance(name, str) or not name or name in zones:
        raise ValueError(f"ambiguous_zone: {name}")
    zones[name] = kind


def _ascii(path):
    dimension = count = None
    zones = {}
    with path.open(encoding="ascii") as stream:
        for line in stream:
            if match := re.match(r"\s*\(2\s+([23])\s*\)", line):
                dimension = int(match[1])
            elif match := re.match(r"\s*\(12\s+\(0\s+(\w+)\s+(\w+)\s+", line):
                count = int(match[2], 16) - int(match[1], 16) + 1
                if count < 1:
                    raise ValueError("invalid_cell_range")
            elif match := re.match(r'\s*\((?:39|45)\s*\(\s*\w+\s+([^\s()]+)\s+("[^"]+"|[^\s()]+)', line):
                _add(zones, match[2].strip('"'), match[1].lower())
    return dict(dimension=dimension, cell_count=count, zones=zones, kernel_used="ascii-msh",
                sha256=sha256_file(path))


def _column(group, key):
    if key not in group:
        return []
    values = group[key][...].reshape(-1).tolist()
    result = []
    for value in values:
        if isinstance(value, bytes) and key in {"name", "zoneType"}:
            result.extend(value.decode("utf-8").rstrip(";").split(";"))
        elif type(value) is int:
            result.append(value)
        else:
            raise ValueError(f"invalid_zone_column: {key}")
    return result


def _rows(group, codes, hazards):
    names = _column(group, "name")
    kinds = _column(group, "zoneType")
    if not kinds:
        kinds = ["unknown"] * len(names)
    for name, kind in zip(names, kinds, strict=True):
        if isinstance(kind, str) and kind.isdecimal():
            kind = int(kind)
        if isinstance(kind, int):
            kind = codes.get(kind, f"unknown:{kind}")
        if kind.startswith("unknown"):
            hazards.append(f"unresolved_zone_type:{name}")
        yield name, kind


def _hdf5(path):
    import h5py
    import numpy as np

    zones, ids, connectivity = {}, {}, {}
    hazards = []
    with h5py.File(path, "r") as file:
        # Never follow links or read virtual/external storage outside the confined input.
        dims = set()

        def inspect(name, obj):
            if isinstance(obj, h5py.Dataset):
                if obj.is_virtual or obj.external:
                    raise ValueError("external_hdf5_storage")
                if "coords" in name and obj.ndim == 2 and obj.shape[1] in (2, 3):
                    dims.add(obj.shape[1])
            elif isinstance(obj, h5py.Group):
                for key in obj:
                    if not isinstance(obj.get(key, getlink=True), h5py.HardLink):
                        raise ValueError("external_hdf5_link")

        inspect("", file)
        file.visititems(inspect)
        mesh = file.get("meshes/1", file)
        dimension = np.asarray(mesh.attrs["dimension"]).item() if "dimension" in mesh.attrs else None
        if dimension is None and len(dims) == 1:
            dimension = dims.pop()
        if dimension is not None and (type(dimension) is not int or dimension not in (2, 3)):
            raise ValueError("invalid_mesh_dimension")
        count = np.asarray(mesh.attrs["cellCount"]).item() if "cellCount" in mesh.attrs else None
        cells = mesh.get("cells/zoneTopology", {})
        faces = mesh.get("faces/zoneTopology", {})
        cell_names = []
        for name, kind in _rows(cells, _CELL, hazards):
            _add(zones, name, kind)
            cell_names.append(name)
        if keys := _column(cells, "id"):
            ids = dict(zip(keys, cell_names, strict=True))
            if len(ids) != len(keys) or any(k <= 0 for k in keys):
                raise ValueError("invalid_cell_zone_ids")
        if "minId" in cells and "maxId" in cells:
            ranges = sorted(zip(_column(cells, "minId"), _column(cells, "maxId"), strict=True))
            last = 0
            for lo, hi in ranges:
                if lo != last + 1 or hi < lo:
                    raise ValueError("invalid_cell_ranges")
                last = hi
            if count is not None and count != last:
                raise ValueError("conflicting_cell_count")
            count = last or None
        if count is not None and (type(count) is not int or count < 1):
            raise ValueError("invalid_cell_count")
        neighbours = [_column(faces, k) for k in ("c0", "c1")]
        face_zones = {}
        for i, (name, kind) in enumerate(_rows(faces, _FACE, hazards)):
            _add(zones, name, kind)
            if kind != "interior":
                face_zones[name] = kind
            if any(i >= len(col) for col in neighbours):
                continue  # A missing side is not a measured zero.
            adjacent = [col[i] for col in neighbours if col[i]]
            if adjacent:
                if all(k in ids for k in adjacent):
                    connectivity[name] = list(dict.fromkeys(ids[k] for k in adjacent))
                else:
                    hazards.append(f"unknown_adjacent_cell_zone:{name}")
                    connectivity[name] = []

    audit = audit_mesh_h5(path)
    return dict(dimension=dimension, cell_count=count, zones=zones, boundaries=face_zones, connectivity=connectivity,
                bbox_raw=audit["bbox_raw"], sha256=audit["sha256"], kernel_used="h5py",
                hazards=hazards + audit["pitfalls"])


def introspect_cff(input_path, *, declared_unit=None, data_path=None) -> TopologyManifest:
    path = Path(input_path)
    name = path.name.lower()
    if not name.endswith((".msh", ".msh.h5", ".cas.h5")):
        raise ValueError("unsupported_cff_format")
    if declared_unit not in (None, "unknown", "m", "mm", "in"):
        raise ValueError("invalid_declared_unit")
    kind = "case" if name.endswith(".cas.h5") else "mesh"
    digest = sha256_file(path)
    info = _ascii(path) if name.endswith(".msh") else _hdf5(path)
    if digest != info["sha256"]:
        raise ValueError("input_changed_during_discovery")
    if data_path is not None:
        import h5py
        data = Path(data_path)
        if kind != "case" or not data.name.lower().endswith(".dat.h5") or not h5py.is_hdf5(data):
            raise ValueError("invalid_case_data_pair")
        kind = "case_data"
        info.update(data_rel_path=input_reference(data), data_sha256=sha256_file(data))
    zones = info["zones"]
    regions = {z: k for z, k in zones.items() if k in ("fluid", "solid")}
    faces = info.pop("boundaries", None)
    if faces is None:
        faces = {z: k for z, k in zones.items() if z not in regions and k != "interior"}
    pairs = {z: z + "-shadow" for z, k in faces.items()
             if k == "periodic" and faces.get(z + "-shadow") in ("periodic", "periodic-shadow")}
    manifest = TopologyManifest(
        source_kind=kind, rel_path=input_reference(path), coord_unit=declared_unit or "unknown",
        regions=regions, boundaries=faces, interfaces=[z for z, k in faces.items() if k == "interface"],
        periodic_pairs=pairs, **info,
    )
    manifest.missing_facts = [key for key in ("dimension", "cell_count", "bbox_raw", "regions", "boundaries", "connectivity")
                              if not getattr(manifest, key)]
    if manifest.coord_unit == "unknown":
        manifest.missing_facts.append("coord_unit")
    return manifest
