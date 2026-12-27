"""Verify wall-to-core prism columns using the exported face connectivity."""
from __future__ import annotations

import math

import numpy as np


class PrismColumns:
    """A prism has two triangular caps and three quadrilateral side faces."""

    def __init__(self, types):
        self.prisms = np.array([False, *(t == "6" for t in types)], dtype=bool)
        self.sides = bytearray(len(types)+1)
        self.counts = bytearray(len(types)+1)
        self.caps = np.zeros((len(types)+1, 2, 4), dtype=np.int64)
        self.roots = []

    def _add(self, cell, other, nodes):
        if not self.prisms[cell]:
            if len(nodes) == 4:
                raise ValueError("quadrilateral_on_tetrahedron")
            return
        if len(nodes) == 4:
            if self.sides[cell] >= 3:
                raise ValueError("extra_prism_side")
            self.sides[cell] += 1
        else:
            slot = self.counts[cell]
            if slot >= 2:
                raise ValueError("extra_prism_cap")
            self.caps[cell, slot] = (other, *nodes)
            self.counts[cell] += 1

    def face(self, kind, nodes, owner, other):
        if kind == 3:
            if len(nodes) != 3 or not self.prisms[owner]:
                raise ValueError("wall_not_on_prism_cap")
            self.roots.append(owner)
        self._add(owner, other, nodes)
        if other:
            self._add(other, owner, nodes[::-1])

    def measure(self, xyz, offsets):
        n = len(self.roots)
        if (not n or not len(offsets) or any(type(v) not in (int, float) or not math.isfinite(v)
                or v <= prev for prev, v in zip([0., *offsets[:-1]], offsets, strict=True))):
            raise ValueError("invalid_prism_depths")
        if (not np.all(np.frombuffer(self.counts, dtype=np.uint8)[self.prisms] == 2)
                or not np.all(np.frombuffer(self.sides, dtype=np.uint8)[self.prisms] == 3)):
            raise ValueError("incomplete_prism_faces")
        current = np.array(self.roots)
        previous = np.zeros(n, dtype=np.int64)
        columns = np.arange(n)
        visited = np.zeros_like(self.prisms)
        thicknesses = []
        for index in range(len(offsets)):
            if (not np.all(self.prisms[current]) or np.any(visited[current])
                    or len(np.unique(current)) != n):
                raise ValueError("broken_prism_stack")
            visited[current] = True
            faces = self.caps[current]
            bottom = faces[:, :, 0] == previous[:, None]
            if not np.all(bottom.sum(axis=1) == 1):
                raise ValueError("ambiguous_prism_caps")
            entry = bottom[:, 1].astype(int)
            base = faces[columns, entry, 1:]
            top = faces[columns, 1-entry, 1:]
            if np.any(base[:, :, None] == top[:, None, :]):
                raise ValueError("collapsed_prism_column")
            pts = xyz[base-1]
            if not index:
                # Fluent face winding points into the owner at a wall.
                raw = np.cross(pts[:, 1]-pts[:, 0], pts[:, 2]-pts[:, 0])
                lengths = np.linalg.norm(raw, axis=1)
                if not np.all(np.isfinite(lengths) & (lengths > 0)):
                    raise ValueError("degenerate_wall_triangle")
                normals = raw/lengths[:, None]
            delta = (xyz[top-1]-pts).mean(axis=1)
            thicknesses.append(np.einsum("ij,ij->i", delta, normals))
            previous, current = current, faces[columns, 1-entry, 0]
        completed = int(np.count_nonzero((current > 0) & ~self.prisms[current]))
        if completed != n or not np.array_equal(visited, self.prisms):
            raise ValueError("incomplete_wall_to_core_coverage")
        depths = np.array(thicknesses)
        if not np.all(np.isfinite(depths) & (depths > 0)):
            raise ValueError("nonpositive_normal_prism_height")
        nominal = np.diff([0., *offsets])
        # Wall facets approximate the original smooth CAD tangents. Their
        # projected height can vary even for a uniform normal extrusion.
        ratios = depths/nominal[:, None]
        growth = depths[1:]/depths[:-1]
        expected = nominal[1:]/nominal[:-1]
        if not np.isfinite(ratios).all() or (growth.size and
                not np.allclose(growth, expected[:, None], rtol=1e-5, atol=0.)):
            raise ValueError("inconsistent_measured_prism_growth")
        return dict(wall_triangles=n, traced_columns=completed, traced_prisms=int(visited.sum()),
                    coverage=completed/n, layers=len(offsets),
                    first_height_m=_distribution(depths[0]), total_depth_m=_distribution(depths.sum(axis=0)),
                    measured_to_nominal=_distribution(ratios),
                    growth=_distribution(growth) if growth.size else None,
                    definition="cap_centroid_increment_projected_on_base_wall_normal")


def _distribution(values):
    fields = ["min", "p05", "median", "p95", "max"]
    samples = np.percentile(values, [0, 5, 50, 95, 100])
    if not np.all(np.isfinite(samples)):
        raise ValueError("invalid_prism_measurements")
    return dict(zip(fields, map(float, samples), strict=True))
