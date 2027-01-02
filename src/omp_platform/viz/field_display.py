"""Display-only reconstruction of planar cell fields on their original support."""
from __future__ import annotations

import numpy as np
from scipy.ndimage import gaussian_filter


def _triangles(polygons):
    """Triangulate each face separately. A global Delaunay would bridge holes and ducts."""
    lengths = np.fromiter(map(len, polygons), dtype=np.int64)
    if not lengths.size or np.any(lengths < 3):
        raise ValueError('Invalid field polygons')
    xy, ids = np.unique(np.asarray(np.concatenate(polygons), dtype=float), axis=0, return_inverse=True)
    ids = ids.ravel()
    if xy.ndim != 2 or xy.shape[1] != 2 or not np.isfinite(xy).all():
        raise ValueError('Invalid field coordinates')
    if np.all(lengths == 3):
        return xy, ids.reshape(-1, 3), np.arange(len(lengths))

    import pyvista as pv

    cells = np.insert(ids, lengths.cumsum() - lengths, lengths)
    surface = pv.PolyData(np.column_stack((xy, np.zeros(len(xy)))), cells)
    surface.cell_data['face'] = np.arange(len(lengths))
    mesh = surface.triangulate()
    owners = np.asarray(mesh.cell_data['face'])
    if not np.array_equal(np.bincount(owners), lengths - 2):
        raise ValueError('Incomplete field triangulation')
    return xy, np.asarray(mesh.regular_faces), owners


def _node_field(polygons, values):
    from matplotlib.tri import Triangulation

    xy, triangles, owner = _triangles(polygons)
    vertices = xy[triangles]
    a = np.roll(vertices, 1, axis=1) - vertices
    b = np.roll(vertices, -1, axis=1) - vertices
    area2 = np.abs(a[:, :, 0]*b[:, :, 1] - a[:, :, 1]*b[:, :, 0])
    if not np.isfinite(area2).all() or np.any(area2 == 0):
        raise ValueError('Degenerate field triangle')
    # Angles add across a diagonal. Splitting a quad cannot give one corner two votes.
    weights = np.arctan2(area2, (a*b).sum(axis=2))
    counts = np.bincount(triangles.ravel(), weights.ravel())
    nodes = np.bincount(triangles.ravel(), (weights * values[owner, None]).ravel()) / counts
    mesh = Triangulation(*xy.T, triangles=triangles)
    # Only a filled rectangle may use a spatial filter. Holes, slits and unrelated
    # boundaries must never be joined by a convolution over the bounding box.
    neighbors = mesh.neighbors  # Matplotlib orients all triangles counterclockwise here.
    edges = np.stack((mesh.triangles, np.roll(mesh.triangles, -1, axis=1)), axis=2)
    boundary = edges[neighbors == -1]
    if not boundary.size or np.bincount(boundary.ravel()).max() > 2:
        raise ValueError('Ambiguous field connectivity at a point contact')
    lo, hi = xy.min(0), xy.max(0)
    tolerance = np.finfo(float).eps * 128 * max(hi-lo)
    outer = ((np.abs(xy[boundary] - lo) <= tolerance).all(axis=1)
             | (np.abs(xy[boundary] - hi) <= tolerance).all(axis=1)).any(axis=1)
    # Use the area per original face, independent of triangulation within that face.
    face_length = np.sqrt(area2[:, 0].sum() / (2 * len(values)))
    sigma = min(.03 * min(hi-lo), .35 * face_length) if outer.all() else 0.
    return mesh, nodes, float(sigma)


def _sample(mesh, nodes, sigma, bounds, window=None):
    from matplotlib.tri import LinearTriInterpolator

    lo = np.array([mesh.x.min(), mesh.y.min()])
    hi = np.array([mesh.x.max(), mesh.y.max()])
    if window is not None:
        if sigma:
            raise ValueError('Cannot refilter a cropped field')
        x0, x1, y0, y1 = window
        lo = np.maximum(lo, [x0, y0])
        hi = np.minimum(hi, [x1, y1])
        if not np.isfinite([lo, hi]).all() or np.any(hi <= lo):
            raise ValueError('Invalid field detail window')
    span = hi - lo
    # Keep enough samples across thin ducts for the magnified panels.
    resolution = np.clip(3 * np.sqrt(len(mesh.triangles) * span.max() / span.min()), 1024, 2048)
    nx, ny = np.maximum(256, np.ceil(resolution * span / span.max()).astype(int))
    dx, dy = span / [nx, ny]
    x = lo[0] + (.5 + np.arange(nx)) * dx
    y = lo[1] + (.5 + np.arange(ny)) * dy
    field = LinearTriInterpolator(mesh, nodes)(*np.meshgrid(x, y))
    if not field.count() or not np.isfinite(field).all():
        raise ValueError('Invalid reconstructed field')
    if sigma:
        if np.ma.is_masked(field):
            raise ValueError('Unexpected gap in rectangular field')
        field = gaussian_filter(field.data, (sigma/dy, sigma/dx), mode='reflect', truncate=3)
    return np.clip(field, *bounds), (lo[0], hi[0], lo[1], hi[1])


class _PlaneField:
    """Use one reconstruction and one physical smoothing scale across views."""

    def __init__(self, polygons, values, mode, point_ids=None):
        self.polygons = polygons
        self.values = np.asarray(values, float)
        if self.values.shape != (len(polygons),) or not self.values.size or not np.isfinite(self.values).all():
            raise ValueError('Incomplete field coverage')
        self.bounds = [float(self.values.min()), float(self.values.max())]
        self.samples = self.mesh = None
        self.sigma = 0.
        self.reason = None
        if mode == 'smooth' and point_ids is not None:
            ids = np.concatenate(point_ids)
            points = np.concatenate(polygons)
            if len(ids) != len(points):
                raise ValueError('VIZ_SUPPORT_MISMATCH')
            _, indices, inverse = np.unique(ids, return_index=True, return_inverse=True)
            if not np.array_equal(points[indices][inverse.ravel()], points):
                raise ValueError('VIZ_SUPPORT_MISMATCH')
            if len(indices) != len(np.unique(points, axis=0)):
                self.reason = 'coincident_boundaries'
                mode = 'cell'
        if mode == 'smooth':
            self.mesh, self.nodes, self.sigma = _node_field(polygons, self.values)
            if not np.isfinite(self.nodes).all():
                raise ValueError('Invalid node reconstruction')
        elif mode != 'cell':
            raise ValueError('Unsupported field display mode')

    def prepare(self, sigma, unit):
        if self.mesh is None:
            return dict(method='cell_constant', raw_range=self.bounds, display_range=self.bounds,
                        coordinate_unit=unit, reason=self.reason or 'cell')
        self.sigma = sigma
        self.samples, self.extent = _sample(self.mesh, self.nodes, sigma, self.bounds)
        displayed = [float(self.samples.min()), float(self.samples.max())]
        return dict(method='angle_weighted_linear', raw_range=self.bounds, display_range=displayed,
                    gaussian_sigma=sigma, coordinate_unit=unit, grid_shape=list(self.samples.shape))

    def draw(self, ax, cmap, lo, hi, *, window=None, detail_record=None):
        if self.samples is not None:
            from matplotlib import colormaps, colors

            palette = colormaps[cmap]
            continuous = colors.LinearSegmentedColormap.from_list(cmap, palette(np.linspace(0, 1, palette.N)),
                                                                  N=1024)
            samples, extent = self.samples, self.extent
            if window is not None and not self.sigma:
                # Sample the original triangles at zoom resolution. Interpolating a coarse
                # raster would either pixelate the detail or smear values through holes.
                samples, extent = _sample(self.mesh, self.nodes, 0., self.bounds, window)
                if detail_record is not None:
                    detail_record.update(grid_shape=list(samples.shape), extent=list(map(float, extent)),
                                         display_range=[float(samples.min()), float(samples.max())])
            return ax.imshow(samples, origin='lower', extent=extent, cmap=continuous, vmin=lo, vmax=hi,
                             interpolation='nearest' if np.ma.is_masked(samples) else 'bilinear',
                             interpolation_stage='data')
        from matplotlib.collections import PolyCollection

        artist = PolyCollection(self.polygons, array=self.values, cmap=cmap, edgecolors='none',
                                antialiased=False, rasterized=True)
        artist.set_clim(lo, hi)
        ax.add_collection(artist)
        return artist


def plane_fields(panels, style, unit, *, point_ids=None):
    """Choose one physical filter width across the comparison, including all zooms."""
    fields = [_PlaneField(p, v, style.get('field_display', 'smooth'),
                          point_ids[i] if point_ids is not None else None)
              for i, (p, v) in enumerate(panels)]
    sigma = 0. if style.get("regional") else min(f.sigma for f in fields)
    details = dict(display_only=True, panels=[f.prepare(sigma, unit) for f in fields])
    from .diagnostics import extrema
    for field, record in zip(fields, details["panels"]):
        if field.samples is not None:
            record["diagnostics"] = extrema(field, style.get("absolute_limit"))
    if sigma:
        details.update(gaussian_boundary='reflect', truncate_sigma=3)
    return fields, details
