"""Numerical diagnostics in the physical plane, independent of the output raster."""
from __future__ import annotations

import numpy as np


def centroids(polygons):
    """Area centroids. Translate before summation for distant origins."""
    lengths = np.fromiter(map(len, polygons), dtype=int)
    start = np.cumsum(lengths) - lengths
    pts = np.concatenate(polygons)
    origin = pts[start]
    xy = pts - np.repeat(origin, lengths, axis=0)
    after = np.roll(xy, -1, axis=0)
    after[start + lengths - 1] = 0
    cross = xy[:, 0] * after[:, 1] - xy[:, 1] * after[:, 0]
    double = np.add.reduceat(cross, start)
    if np.any(double == 0) or not np.all(np.isfinite(double)):
        raise ValueError("VIZ_INVALID_AREAS")
    centers = origin + np.add.reduceat((xy + after) * cross[:, None], start, axis=0) / (3 * double[:, None])
    return centers, abs(double) / 2


def sample(field, xy):
    """Pointwise display reconstruction, no extrapolation through a masked area."""
    if hasattr(field, "parts"):
        vals = np.full(len(xy), np.nan)
        counts = np.zeros(len(xy), dtype=int)
        for part in field.parts:
            part_values = sample(part, xy)
            ok = np.isfinite(part_values)
            counts += ok
            vals[ok] = part_values[ok]
        vals[counts != 1] = np.nan
        return vals
    if field.sigma:
        from scipy.ndimage import map_coordinates
        a, b, c, d = field.extent
        h, w = field.samples.shape
        uv = (xy - [a, c]) * [w/(b-a), h/(d-c)] - .5
        vals = map_coordinates(field.samples, uv[:, ::-1].T, order=1, mode="constant", cval=np.nan)
    else:
        from matplotlib.tri import LinearTriInterpolator
        vals = LinearTriInterpolator(field.mesh, field.nodes)(*xy.T).filled(np.nan)
    return np.asarray(vals)


def extrema(field, limit):
    centers, areas = centroids(field.polygons)
    a, b, c, d = field.extent
    h, w = field.samples.shape
    pitch = np.array([(b-a)/w, (d-c)/h])
    out = dict(grid_spacing=pitch.tolist(), valid_fraction=float(np.ma.count(field.samples) / (w*h)),
               center_method="polygon_area_centroid", area_mean=float(np.average(field.values, weights=areas)))
    ids = [int(field.values.argmin()), int(field.values.argmax())]
    same = sample(field, centers[ids])
    for kind, i, value in zip(("minimum", "maximum"), ids, same):
        extreme = np.ma.argmin if kind == "minimum" else np.ma.argmax
        y, x = np.unravel_index(extreme(field.samples), (h, w))
        peak = [a, c] + pitch * [x+.5, y+.5]
        raw = float(field.values[i])
        valid = np.isfinite(value)
        delta = float(value - raw) if valid else None
        out[kind] = dict(raw=raw, index=i, ties=int((field.values == raw).sum()), center=centers[i].tolist(),
                         same_center=float(value) if valid else None, delta=delta,
                         sampled=float(field.samples[y, x]), sampled_position=peak.tolist(),
                         displacement=float(np.linalg.norm(peak-centers[i])),
                         reason=None if valid else "outside_reconstruction_support")
    out["absolute_limit"] = limit
    if limit is not None:
        out["comparison_required"] = any(out[k]["delta"] is None or abs(out[k]["delta"]) > limit
                                         for k in ("minimum", "maximum"))
    return out


def raster_statistics(image, xlim, ylim, path=None):
    """Measure the actual pre-colormap samples in the visible view, including regional zooms."""
    a, b, c, d = image.get_extent()
    values = np.ma.masked_invalid(image.get_array())
    h, w = values.shape
    pitch = np.array([(b-a)/w, (d-c)/h])
    x = a + (np.arange(w)+.5)*pitch[0]
    y = c + (np.arange(h)+.5)*pitch[1]
    ix = np.flatnonzero((x >= xlim[0]) & (x <= xlim[1]))
    iy = np.flatnonzero((y >= ylim[0]) & (y <= ylim[1]))
    view = values[np.ix_(iy, ix)]
    if not view.count():
        raise ValueError("VIZ_EMPTY_CUT")
    if path is not None:
        from .measurements import save_grid
        save_grid(path, view)
    record = dict(grid_spacing_m=pitch.tolist(), valid_fraction=float(view.count()/view.size),
                  valid_count=int(view.count()), shape=list(view.shape),
                  origin_m=[float(x[ix[0]]), float(y[iy[0]])])
    for name, locate in (("minimum", np.ma.argmin), ("maximum", np.ma.argmax)):
        j, i = np.unravel_index(locate(view), view.shape)
        record[name] = dict(value=float(view[j, i]), index_yx=[int(j), int(i)], position_m=[float(x[ix[i]]), float(y[iy[j]])])
    return record


def profile(data, line, field=None):
    """Return true line/cell intersections, with separate midpoint and cell-centre values."""
    import shapely
    from .planes import project
    points, _ = project(data.points_m, normal=data.normal)
    start, end = np.asarray(line, float).reshape(2, 2)
    length = np.linalg.norm(end-start)
    if not length:
        raise ValueError("VIZ_INVALID_PROFILE")
    direction = (end-start)/length
    segment = shapely.LineString([start, end])
    lower, upper = np.minimum(start, end), np.maximum(start, end)
    lengths = np.fromiter(map(len, data.faces), dtype=int)
    offsets = np.cumsum(lengths)-lengths
    idx = np.concatenate(data.faces)
    coords = points[idx]
    inside = (np.minimum.reduceat(coords, offsets, axis=0) <= upper).all(1)
    inside &= (np.maximum.reduceat(coords, offsets, axis=0) >= lower).all(1)
    rows = []
    regions = np.repeat([name for name, _ in data.regions], [n for _, n in data.regions]) if data.regions else None
    for i in np.flatnonzero(inside):
        polygon = shapely.Polygon(points[list(data.faces[i])])
        if not polygon.is_valid:
            raise ValueError("VIZ_INVALID_AREAS")
        for part in shapely.get_parts(polygon.intersection(segment)):
            if not part.length:
                continue
            ab = np.asarray(part.coords)
            lo, hi = sorted((ab[[0, -1]]-start) @ direction)
            x, y = polygon.centroid.coords[0]
            rows.append(dict(cell=int(i), source_index=data.source_indices[i] if data.source_indices else None,
                             region=str(regions[i]) if regions is not None else None, start_m=float(lo), end_m=float(hi), x_m=x, y_m=y,
                             distance_m=float(([x, y]-start) @ direction), original=data.values[i]))
    if not rows:
        raise ValueError("VIZ_EMPTY_CUT")
    rows.sort(key=lambda r: r["start_m"])
    centers = np.array([[r["x_m"], r["y_m"]] for r in rows])
    midpoints = np.array([start + direction * (r["start_m"]+r["end_m"]) / 2 for r in rows])
    vals = sample(field, np.vstack([centers, midpoints])) if field is not None else None
    last = None
    tolerance = 128 * np.finfo(float).eps * max(length, abs(start).max(), abs(end).max())
    for i, row in enumerate(rows):
        row["same_center"] = float(vals[i]) if vals is not None and np.isfinite(vals[i]) else None
        row["at_midpoint"] = float(vals[i+len(rows)]) if vals is not None and np.isfinite(vals[i+len(rows)]) else None
        if last and row["start_m"] < last["end_m"] - tolerance:
            raise ValueError("VIZ_AMBIGUOUS_PROFILE_EDGE")
        row["segment_start"] = last is None or last["region"] != row["region"] or bool(row["start_m"] > last["end_m"] + tolerance)
        if not row["segment_start"] and last["same_center"] is not None and row["same_center"] is not None:
            ds = row["distance_m"] - last["distance_m"]
            raw = row["original"] - last["original"]
            shown = row["same_center"] - last["same_center"]
            cutoff = 128*np.finfo(float).eps*max(abs(row["original"]), abs(last["original"]))
            row.update(raw_step=raw, display_step=shown, raw_slope=raw/ds if ds > tolerance else None,
                       display_slope=shown/ds if ds > tolerance else None,
                       attenuation=1-abs(shown/raw) if abs(raw) > cutoff else None)
        last = row
    return rows


def draw_profile(ax, rows, unit, font, *, line=None, quantity=None, regions=()):
    """Distance is measured from the requested endpoint, including any unsupported lead-in."""
    from matplotlib.ticker import MaxNLocator
    from matplotlib.collections import LineCollection
    from matplotlib.patches import Rectangle
    from .labels import display_unit
    x = np.array([r["distance_m"]*1000 for r in rows])
    y = np.array([r["original"] for r in rows])
    segments = [[(r[key]*1000, r["original"]) for key in ("start_m", "end_m")] for r in rows]
    ax.add_collection(LineCollection(segments, colors="#a2431e", linewidths=.8))
    boundaries = [i for i, r in enumerate(rows) if r["segment_start"]] + [len(rows)]
    segmented = len(regions) > 1
    labelled = False
    for i, end in zip(boundaries, boundaries[1:]):
        section = rows[i:end]
        if any(r["at_midpoint"] is not None for r in section):
            ax.plot([(r["start_m"]+r["end_m"])*500 for r in section],
                    [r["at_midpoint"] for r in section], lw=1.1, color="#006e73",
                    label=None if labelled else "Reconstruction")
            labelled = True
        if segmented:
            start, stop = section[0]["start_m"]*1000, section[-1]["end_m"]*1000
            rid = regions.index(section[0]["region"])
            color = ("#dce5ed", "#f3cd89", "#a1d9d7", "#dacbe8")[rid % 4]
            ax.add_patch(Rectangle((start, .005), stop-start, .105,
                                    transform=ax.get_xaxis_transform(), edgecolor="white",
                                    lw=.55, facecolor=color, zorder=1))
            if i:
                ax.axvline(start, ymin=.11, color=".62", lw=.55, ls=":", zorder=0)
            if line is not None:
                length = np.linalg.norm(np.subtract(line[2:], line[:2]))*1000
                if (stop-start)/length*ax.bbox.width*72/ax.figure.dpi > 1.55*font:
                    ax.text((start+stop)/2, .059, f"R{rid+1}", transform=ax.get_xaxis_transform(),
                            ha="center", va="center", fontsize=font, color="#1b3243")
    ax.scatter(x, y, s=12, facecolor="white", edgecolor="#a2431e", lw=.7, zorder=4, label="Cell centres")
    i = int(y.argmax())
    v = rows[i]["same_center"]
    if v is not None:
        ax.vlines(x[i], min(y[i], v), max(y[i], v), color="#222222", linestyles="dashed", lw=.7)
        ax.plot(x[i], v, marker="x", ms=5, color="#006e73", zorder=5)
        label = ax.annotate(f"Raw {y[i]:.4g}\nAt centre {v:.4g}", (x[i], y[i]),
                            xytext=(-9 if i > len(rows)/2 else 9, -2), textcoords="offset points",
                            va="top", ha="right" if i > len(rows)/2 else "left", fontsize=font,
                            bbox=dict(fc="white", ec="none", alpha=.88, pad=1.4))
        label.set_gid("profile-extreme")
    if line is not None:
        total = np.linalg.norm(np.subtract(line[2:], line[:2]))*1000
        ax.set_xlim(min(0., x.min()), max(total, x.max()))
        if rows[0]["start_m"] > total*1.e-12:
            start = rows[0]["start_m"]*1000
            ax.axvline(start, color=".45", ls=":", lw=.6)
    if segmented:
        lo, hi = ax.get_ylim()
        ax.set_ylim(lo-.16*(hi-lo), hi+.04*(hi-lo))
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1.), ncol=2, frameon=False, fontsize=font)
    ax.set_xlabel("Distance from S1 towards S2 (mm)" if line else "Distance along line (mm)", fontsize=font)
    ax.set_ylabel(f"{quantity} ({display_unit(unit)})" if quantity else display_unit(unit), fontsize=font)
    ax.yaxis.set_major_locator(MaxNLocator(4))
    ax.tick_params(labelsize=font)


def place_peak_label(ax, label, rows, renderer):
    """Keep both lines of text away from cell centres and reconstruction segments."""
    from matplotlib.path import Path
    centers = ax.transData.transform([(r["distance_m"]*1000, r["original"]) for r in rows])
    # A vertical region guide may pass under the label's backing. Only data curves must be clear.
    paths = [line.get_path().transformed(line.get_transform()) for line in ax.lines
             if line.get_transform() == ax.transData]
    raw = [Path(ax.transData.transform([(r[k]*1000, r["original"]) for k in ("start_m","end_m")]))
           for r in rows]
    direction = -1 if label.get_ha() == "right" else 1
    first = (label.get_position(), label.get_ha(), label.get_va())
    candidates = [first, ((0, 8), "center", "bottom")]
    for height in (3, 12, 24, 36):
        for sign in (direction, -direction):
            align = "right" if sign < 0 else "left"
            candidates.extend([((sign*9, -height), align, "top"), ((sign*9, height), align, "bottom")])
    for pos, ha, va in candidates:
        label.set(position=pos, va=va, ha=ha)
        bb = label.get_window_extent(renderer).padded(ax.figure.dpi*2.5/72)
        if (not ax.bbox.contains(bb.x0, bb.y0) or not ax.bbox.contains(bb.x1, bb.y1)
                or bb.count_contains(centers)):
            continue
        if not any(line.intersects_bbox(bb, filled=False) for line in paths+raw):
            return
    raise ValueError("VIZ_NO_CLEAR_PEAK_LABEL")
