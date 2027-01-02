"""Assemble disjoint CFF regions in physical space, keeping interpolation domains separate."""
from __future__ import annotations

import numpy as np

from .planes import project
from .vizspec import FieldData


def polygons_for(points, faces):
    import shapely
    lengths = np.fromiter(map(len, faces), dtype=int)
    if not len(lengths) or lengths.min() < 3:
        raise ValueError("VIZ_REGION_SURFACE_REQUIRED")
    if lengths.min() == lengths.max():
        return shapely.polygons(points[np.asarray(faces)])
    return np.array([shapely.Polygon(points[list(ids)]) for ids in faces])


def combine(parts):
    import shapely
    first, record = parts[0]
    out_points, faces, spans, weights = [], [], [], []
    footprints = []
    records = []
    for data, info in parts:
        if (data.phase != first.phase or data.association != "cell" or data.normal != first.normal or data.unit != first.unit
                or info.get("measure") != "area" or info.get("time_s") != record.get("time_s")
                or info["case_sha256"] != record["case_sha256"] or info["data_sha256"] != record["data_sha256"]):
            raise ValueError("VIZ_REGION_MISMATCH")
        xy, _ = project(data.points_m, normal=data.normal)
        polygons = polygons_for(xy, data.faces)
        if not shapely.is_valid(polygons).all():
            raise ValueError("VIZ_INVALID_AREAS")
        surface = shapely.coverage_union_all(polygons)
        if not surface.is_valid:
            raise ValueError("VIZ_REGION_OVERLAP")
        if any(surface.intersection(old).area > 0 for old in footprints):
            raise ValueError("VIZ_REGION_OVERLAP")
        footprints.append(surface)
        offset = len(out_points)
        faces.extend(tuple(i+offset for i in face) for face in data.faces)
        out_points.extend(data.points_m)
        spans.append((info["zone"], len(data.values)))
        weights.append(info["area_m2"])
        records.append(info)
    values = tuple(v for data, _ in parts for v in data.values)
    vectors = tuple(v for data, _ in parts for v in data.vectors)
    field = FieldData(points_m=out_points, faces=faces, association="cell", values=values,
                      source_indices=tuple(i for data, _ in parts for i in data.source_indices),
                      vectors=vectors, normal=first.normal, unit=first.unit, regions=spans,
                      phase=first.phase, time_s=first.time_s, source_case=first.source_case,
                      region_roles=(tuple(d.region_roles[0] for d, _ in parts)
                                    if all(d.region_roles for d, _ in parts) else ()),
                      continuous=all(data.continuous for data, _ in parts))
    mean = float(np.average([r["area_mean"] for r in records], weights=weights))
    variance = np.average([r["area_std"]**2 + (r["area_mean"]-mean)**2 for r in records], weights=weights)
    info = dict(record, zone=None, regions=records, area_mean=mean, area_m2=sum(weights),
                area_std=float(np.sqrt(variance)))
    return field, info


class RegionalField:
    """One masked sample lattice for all regions; evaluate only on their own triangles."""
    sigma = 0.

    def __init__(self, parts):
        self.parts = parts

    def draw(self, ax, cmap, lo, hi, *, window=None):
        from matplotlib.tri import LinearTriInterpolator
        low = np.min([[p.mesh.x.min(), p.mesh.y.min()] for p in self.parts], axis=0)
        high = np.max([[p.mesh.x.max(), p.mesh.y.max()] for p in self.parts], axis=0)
        if window:
            low, high = np.asarray(window)[[0, 2]], np.asarray(window)[[1, 3]]
        span = high - low
        nx, ny = np.maximum(256, np.ceil(1800 * span / span.max()).astype(int))
        dx, dy = span / [nx, ny]
        raster = np.full((ny, nx), np.nan)
        x = low[0] + (np.arange(nx) + .5)*dx
        for part in self.parts:
            lin = LinearTriInterpolator(part.mesh, part.nodes)
            for begin in range(0, ny, 128):
                dest = raster[begin:begin+128]
                y = low[1] + (begin + np.arange(len(dest)) + .5)*dy
                candidate = lin(*np.meshgrid(x, y)).filled(np.nan)
                valid = np.isnan(dest) & np.isfinite(candidate)
                dest[valid] = candidate[valid]
        if not np.isfinite(raster).any():
            raise ValueError("VIZ_EMPTY_CUT")
        ax.imshow(np.ma.masked_invalid(raster), origin="lower", cmap=cmap, vmin=lo, vmax=hi,
                  extent=(low[0], high[0], low[1], high[1]), interpolation="nearest")
