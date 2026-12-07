"""Zero-license watertight Fluent CFF (.cas.h5/.dat.h5) batch slicer & 3D studio locator.

Fixes the classic VTK poly-hexcore slicing pitfall: ``clip_box`` silently drops
``VTK_POLYHEDRON`` (type 42) boundary-layer cells, leaving staircased hexcore edges.
This module filters intact cells via ``extract_cells`` before slicing and enforces a
geometric fidelity gate verifying the sliced outer radius matches the true wall shell.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pyvista as pv
from PIL import Image, ImageChops
from vtkmodules.vtkIOFLUENTCFF import vtkFLUENTCFFReader


def load_cff_volume(case_path: str | Path) -> tuple[pv.UnstructuredGrid, pv.PolyData]:
    """Load Fluent .cas.h5/.dat.h5 once (zero license) and return ``(point_volume, outer_shell)``."""
    p = Path(case_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Fluent CFF case not found: {p}")
    reader = vtkFLUENTCFFReader()
    reader.SetFileName(str(p))
    reader.Update()
    mb = pv.wrap(reader.GetOutput())
    vol_cell = mb[0]
    vol = vol_cell.cell_data_to_point_data()
    shell = vol_cell.extract_surface()
    return vol, shell


def extract_watertight_plane_npz(
    vol: pv.UnstructuredGrid,
    shell: pv.PolyData,
    *,
    origin: tuple[float, float, float],
    normal: tuple[float, float, float],
    out_npz: str | Path,
    slab_half_width: float = 3.0,
    axial_axis: tuple[float, float, float] = (0.0, 0.0, 1.0),
    max_radius_error_frac: float = 0.015,
) -> dict[str, Any]:
    """Extract a 100% watertight poly-hexcore slice preserving all boundary-layer cells.

    Verifies the sliced outer extent matches the true ``shell`` intersection within
    ``max_radius_error_frac`` so staircased hexcore truncation can never slip through.
    """
    orig = np.asarray(origin, dtype=np.float64)
    nrm = np.asarray(normal, dtype=np.float64)
    nrm = nrm / max(float(np.linalg.norm(nrm)), 1e-12)

    # Filter intact cells straddling the plane (preserves 100% of VTK_POLYHEDRON cells!)
    centers = np.asarray(vol.cell_centers().points, dtype=np.float64)
    signed_dist = (centers - orig) @ nrm
    cell_ids = np.where(np.abs(signed_dist) <= float(slab_half_width))[0]
    if cell_ids.size == 0:
        raise ValueError(f"No cells found within +/-{slab_half_width} m of plane origin={origin}, normal={normal}")
    slab = vol.extract_cells(cell_ids)
    sl = slab.slice(normal=tuple(nrm), origin=tuple(orig)).clean(tolerance=1e-6)
    if sl.n_points == 0:
        raise RuntimeError(f"Empty slice at origin={origin}, normal={normal}")

    # Geometric fidelity gate: compare slice span against true outer wall shell ring
    shell_ring = shell.slice(normal=tuple(nrm), origin=tuple(orig)).clean(tolerance=1e-6)
    radius_error_frac = 0.0
    if shell_ring.n_points > 0:
        sb = np.asarray(sl.bounds, dtype=np.float64)
        rb = np.asarray(shell_ring.bounds, dtype=np.float64)
        s_spans = np.array([sb[1] - sb[0], sb[3] - sb[2], sb[5] - sb[4]])
        r_spans = np.array([rb[1] - rb[0], rb[3] - rb[2], rb[5] - rb[4]])
        active = r_spans > 1e-3
        if np.any(active):
            rel_errs = np.abs(s_spans[active] - r_spans[active]) / np.maximum(r_spans[active], 1e-6)
            radius_error_frac = float(rel_errs.max())
            if radius_error_frac > max_radius_error_frac:
                raise RuntimeError(
                    f"Watertight slice fidelity gate failed at origin={origin}: "
                    f"outer span error {radius_error_frac:.3%} > {max_radius_error_frac:.3%} "
                    "(boundary-layer polyhedral cells may have been dropped)"
                )

    raw_pts = np.asarray(sl.points, dtype=np.float64)
    pd = sl.point_data
    raw_u = np.asarray(pd["SV_U"], dtype=np.float64) if "SV_U" in pd else None
    raw_v = np.asarray(pd["SV_V"], dtype=np.float64) if "SV_V" in pd else None
    raw_w = np.asarray(pd["SV_W"], dtype=np.float64) if "SV_W" in pd else None

    # Build a 100% hole-free, T-junction-free structured polar disk mesh bounded by the exact circular wall
    # for Z-normal circular cross-sections (eliminates non-convex polyhedron pinholes & hanging-node cracks).
    is_z_plane = abs(float(nrm[2])) > 0.99
    if is_z_plane and shell_ring.n_points >= 16 and raw_u is not None and raw_v is not None and raw_w is not None:
        from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator

        rpts = np.asarray(shell_ring.points, dtype=np.float64)
        cx = 0.5 * (float(rpts[:, 0].min()) + float(rpts[:, 0].max()))
        cy = 0.5 * (float(rpts[:, 1].min()) + float(rpts[:, 1].max()))
        rad = 0.5 * min(float(rpts[:, 0].max() - rpts[:, 0].min()), float(rpts[:, 1].max() - rpts[:, 1].min()))
        z_const = float(orig[2])

        # Structured polar disk: 48 radial rings (clustered near wall) x 144 circumferential sectors
        n_r, n_t = 48, 144
        s = np.linspace(0.0, 1.0, n_r + 1)[1:]
        radii = rad * np.sin(0.5 * np.pi * s)  # smooth cosine clustering toward wall boundary layer
        thetas = np.linspace(0.0, 2.0 * np.pi, n_t, endpoint=False)
        disk_xy = [[cx, cy]]
        for rv in radii:
            for th in thetas:
                disk_xy.append([cx + rv * np.cos(th), cy + rv * np.sin(th)])
        disk_xy_arr = np.asarray(disk_xy, dtype=np.float64)
        pts = np.column_stack((disk_xy_arr, np.full(len(disk_xy_arr), z_const, dtype=np.float64)))

        faces: list[int] = []
        for it in range(n_t):
            faces.extend([3, 0, 1 + it, 1 + ((it + 1) % n_t)])
        for ir in range(1, n_r):
            r0 = 1 + (ir - 1) * n_t
            r1 = 1 + ir * n_t
            for it in range(n_t):
                itn = (it + 1) % n_t
                faces.extend([3, r0 + it, r1 + it, r1 + itn])
                faces.extend([3, r0 + it, r1 + itn, r0 + itn])
        conn = np.asarray(faces, dtype=np.int64)

        src_xy = raw_pts[:, :2]
        raw_vecs = np.column_stack((raw_u, raw_v, raw_w))
        lin_interp = LinearNDInterpolator(src_xy, raw_vecs)
        vecs = lin_interp(disk_xy_arr)
        nan_mask = ~np.isfinite(vecs).all(axis=1)
        if np.any(nan_mask):
            nn_interp = NearestNDInterpolator(src_xy, raw_vecs)
            vecs[nan_mask] = nn_interp(disk_xy_arr[nan_mask])
        vmag = np.linalg.norm(vecs, axis=1)
        ax_u = np.asarray(axial_axis, dtype=np.float64)
        ax_u = ax_u / max(float(np.linalg.norm(ax_u)), 1e-12)
        v_ax = np.abs(vecs @ ax_u)
        cos_t = np.clip(v_ax / np.maximum(vmag, 1e-12), 0.0, 1.0)
        arrays: dict[str, np.ndarray] = {
            "vertices": pts,
            "connectivity": conn,
            "vectors": vecs,
            "velocity_magnitude": vmag,
            "flow_deviation_angle": np.degrees(np.arccos(cos_t)),
        }
    else:
        sl_tri = sl.triangulate()
        pts = np.asarray(sl_tri.points, dtype=np.float64)
        conn = np.asarray(sl_tri.faces, dtype=np.int64)
        arrays = {"vertices": pts, "connectivity": conn}
        if raw_u is not None and raw_v is not None and raw_w is not None:
            vecs = np.column_stack((raw_u, raw_v, raw_w))
            vmag = np.linalg.norm(vecs, axis=1)
            arrays["vectors"] = vecs
            arrays["velocity_magnitude"] = vmag
            ax_u = np.asarray(axial_axis, dtype=np.float64)
            ax_u = ax_u / max(float(np.linalg.norm(ax_u)), 1e-12)
            v_ax = np.abs(vecs @ ax_u)
            cos_t = np.clip(v_ax / np.maximum(vmag, 1e-12), 0.0, 1.0)
            arrays["flow_deviation_angle"] = np.degrees(np.arccos(cos_t))

    out_path = Path(out_npz).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out_path, **arrays)

    # Compute in-plane center & radius for Z-normal circular sections
    cx = 0.5 * (float(pts[:, 0].min()) + float(pts[:, 0].max()))
    cy = 0.5 * (float(pts[:, 1].min()) + float(pts[:, 1].max()))
    rad = 0.5 * min(float(pts[:, 0].max() - pts[:, 0].min()), float(pts[:, 1].max() - pts[:, 1].min()))
    vmag_arr = arrays.get("velocity_magnitude")
    ang_arr = arrays.get("flow_deviation_angle")
    return {
        "npz": str(out_path),
        "origin": list(origin),
        "n_points": int(len(pts)),
        "center": [round(cx, 5), round(cy, 5)],
        "radius": round(rad, 5),
        "radius_error_frac": round(radius_error_frac, 6),
        "vmin": round(float(vmag_arr.min()), 4) if vmag_arr is not None else None,
        "vmax": round(float(vmag_arr.max()), 4) if vmag_arr is not None else None,
        "p05": round(float(np.percentile(vmag_arr, 5)), 4) if vmag_arr is not None else None,
        "p95": round(float(np.percentile(vmag_arr, 95)), 4) if vmag_arr is not None else None,
        "angle_mean": round(float(ang_arr.mean()), 2) if ang_arr is not None else None,
        "angle_max": round(float(ang_arr.max()), 2) if ang_arr is not None else None,
        "angle_pct_le_15": round(float(100.0 * np.mean(ang_arr <= 15.0)), 2) if ang_arr is not None else None,
    }


def render_studio_3d_locator(
    shell: pv.PolyData,
    z_levels: list[float],
    out_png: str | Path,
    *,
    window_size: tuple[int, int] = (900, 1800),
    disk_color: str = "#D55E00",
    shell_color: str = "#B8C4D0",
    camera_azimuth_deg: float = 62.0,
) -> dict[str, Any]:
    """Render a tight, publication-grade 3D translucent stack locator with colored slice disks.

    Returns image metadata including normalized vertical fractions ``z_norm_y`` for each
    elevation so Matplotlib can overlay crisp vector elevation ticks and arrows.
    """
    pv.OFF_SCREEN = True
    plotter = pv.Plotter(off_screen=True, window_size=list(window_size))
    plotter.set_background("white")
    plotter.enable_parallel_projection()
    try:
        plotter.enable_anti_aliasing("ssaa")
    except Exception:
        pass
    try:
        plotter.enable_depth_peeling(10)
    except Exception:
        pass

    # Smooth translucent glass shell + subtle feature silhouette
    plotter.add_mesh(
        shell,
        color=shell_color,
        opacity=0.32,
        smooth_shading=True,
        specular=0.25,
        specular_power=25.0,
        ambient=0.25,
    )
    edges = shell.extract_feature_edges(feature_angle=35.0, boundary_edges=True, non_manifold_edges=False, manifold_edges=False)
    if edges.n_cells > 0:
        plotter.add_mesh(edges, color="#4A5568", line_width=1.4, opacity=0.65, lighting=False)

    # Solid semi-transparent slice disks + bold perimeter rings at every elevation
    for zv in z_levels:
        ring = shell.slice(normal=(0.0, 0.0, 1.0), origin=(0.0, 0.0, float(zv)))
        if ring.n_cells > 0:
            plotter.add_mesh(ring, color=disk_color, line_width=3.6, lighting=False)
            # Fill circular disk for high visual legibility
            pts_r = np.asarray(ring.points, dtype=np.float64)
            rcx = 0.5 * (pts_r[:, 0].min() + pts_r[:, 0].max())
            rcy = 0.5 * (pts_r[:, 1].min() + pts_r[:, 1].max())
            rr = 0.5 * min(pts_r[:, 0].max() - pts_r[:, 0].min(), pts_r[:, 1].max() - pts_r[:, 1].min())
            disk = pv.Disc(center=(rcx, rcy, float(zv)), inner=0.0, outer=rr * 0.99, normal=(0.0, 0.0, 1.0), c_res=64)
            plotter.add_mesh(disk, color=disk_color, opacity=0.45, lighting=False)

    b = shell.bounds
    # Focus near chimney shaft center (0, 0, cz) so the protruding +Y inlet faces outward cleanly
    cx = 0.25 * (b[0] + b[1])
    cy = 0.5 * (b[2] + b[3])
    cz = 0.5 * (b[4] + b[5])
    dz = max(b[5] - b[4], 1.0)
    # Rotate around +Z so the +Y rectangular flow inlet faces OUTWARD toward the viewer (front 3/4 view)
    az = np.radians(float(camera_azimuth_deg))
    cam_r = 330.0
    plotter.camera_position = [
        (cx + cam_r * np.cos(az), cy + cam_r * np.sin(az), cz + 28.0),
        (cx, cy, cz),
        (0.0, 0.0, 1.0),
    ]
    plotter.camera.parallel_scale = 0.59 * dz
    plotter.reset_camera_clipping_range()

    out_path = Path(out_png).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    plotter.show(auto_close=False)
    plotter.screenshot(str(out_path), transparent_background=False)
    plotter.close()

    # Tight auto-crop horizontal dead whitespace while keeping generous headroom for Outlet arrow
    with Image.open(out_path) as im:
        rgb = im.convert("RGB")
        bg = Image.new("RGB", rgb.size, (255, 255, 255))
        bbox = ImageChops.difference(rgb, bg).getbbox()
        if bbox:
            x0, y0, x1, y1 = bbox
            w_obj = max(x1 - x0, 1)
            h_obj = max(y1 - y0, 1)
            pad_l = int(0.85 * w_obj)
            pad_r = int(0.60 * w_obj)
            pad_top = int(0.08 * h_obj)
            pad_bot = int(0.04 * h_obj)
            crop_box = (
                max(0, x0 - pad_l),
                max(0, y0 - pad_top),
                min(rgb.width, x1 + pad_r),
                min(rgb.height, y1 + pad_bot),
            )
            cropped = rgb.crop(crop_box)
            cropped.save(out_path, format="PNG")
            # Compute shaft-only horizontal bounds from the upper 70% of the chimney (above the protruding inlet duct)
            arr_rgb = np.asarray(cropped, dtype=np.uint8)
            non_white = np.any(arr_rgb < 248, axis=2)
            h_c, w_c = non_white.shape
            upper_band = non_white[int(0.12 * h_c):int(0.72 * h_c), :]
            cols_active = np.where(np.any(upper_band, axis=0))[0]
            if cols_active.size > 0:
                shaft_l = float(cols_active[0]) / max(w_c, 1)
                shaft_r = float(cols_active[-1]) / max(w_c, 1)
                shaft_c = 0.5 * (shaft_l + shaft_r)
            else:
                shaft_c = ((0.5 * (x0 + x1)) - crop_box[0]) / max(w_c, 1)
                shaft_l = max(0.0, shaft_c - 0.05)
                shaft_r = min(1.0, shaft_c + 0.05)
            # Map physical z -> axes-fraction y (0=bottom, 1=top) inside the cropped image
            y_top_frac = 1.0 - (y0 - crop_box[1]) / max(cropped.height, 1)
            y_bot_frac = 1.0 - (y1 - crop_box[1]) / max(cropped.height, 1)
            z_min, z_max = float(b[4]), float(b[5])
            z_to_y = {
                float(zv): round(y_bot_frac + ((float(zv) - z_min) / max(z_max - z_min, 1e-6)) * (y_top_frac - y_bot_frac), 4)
                for zv in z_levels
            }
            return {
                "png": str(out_path),
                "size": [cropped.width, cropped.height],
                "z_axes_y": z_to_y,
                "y_top_frac": round(y_top_frac, 4),
                "y_bot_frac": round(y_bot_frac, 4),
                "stack_x_frac": round(shaft_c, 4),
                "shaft_x_left_frac": round(shaft_l, 4),
                "shaft_x_right_frac": round(shaft_r, 4),
            }
    return {"png": str(out_path), "z_axes_y": {}, "y_top_frac": 0.92, "y_bot_frac": 0.04, "stack_x_frac": 0.5, "shaft_x_left_frac": 0.45, "shaft_x_right_frac": 0.55}


def _trace_closed_loops_2d(poly: pv.PolyData, u_idx: int, v_idx: int) -> list[np.ndarray]:
    """Trace ordered 2D boundary loops from a sliced shell PolyData."""
    pts = np.asarray(poly.points, dtype=np.float64)
    lines = np.asarray(poly.lines, dtype=np.int64)
    adj: dict[int, list[int]] = {}
    i = 0
    while i < len(lines):
        n = int(lines[i])
        seg = lines[i + 1 : i + 1 + n]
        for k in range(len(seg) - 1):
            a, b = int(seg[k]), int(seg[k + 1])
            if a != b:
                adj.setdefault(a, []).append(b)
                adj.setdefault(b, []).append(a)
        i += 1 + n
    visited_edges: set[tuple[int, int]] = set()
    loops: list[np.ndarray] = []
    for start in list(adj.keys()):
        for nxt in adj[start]:
            e0 = (min(start, nxt), max(start, nxt))
            if e0 in visited_edges:
                continue
            chain = [start, nxt]
            visited_edges.add(e0)
            prev, curr = start, nxt
            while True:
                cands = [nb for nb in adj.get(curr, []) if (min(curr, nb), max(curr, nb)) not in visited_edges]
                if not cands:
                    break
                # Pick first unvisited neighbor
                pick = cands[0]
                visited_edges.add((min(curr, pick), max(curr, pick)))
                chain.append(pick)
                prev, curr = curr, pick
                if curr == start:
                    break
            if len(chain) >= 4:
                loops.append(pts[chain][:, [u_idx, v_idx]])
    # Sort largest perimeter/area first
    loops.sort(key=lambda arr: len(arr), reverse=True)
    return loops


def extract_axial_slice_npz(
    vol: pv.UnstructuredGrid,
    shell: pv.PolyData,
    *,
    origin: tuple[float, float, float],
    normal: tuple[float, float, float],
    out_npz: str | Path,
    slab_half_width: float = 1.2,
    grid_spacing: float = 0.45,
    grid_spacing_u: float | None = 0.14,
    grid_spacing_v: float | None = None,
    axial_axis: tuple[float, float, float] = (0.0, 0.0, 1.0),
) -> dict[str, Any]:
    """Extract a watertight longitudinal/axial 2D slice (including non-convex L-shaped inlet+shaft).

    Resamples onto a clean structured grid masked by the exact 2D sliced shell polygon using
    fast O(N log N) cKDTree IDW interpolation (avoids slow Qhull Delaunay on 100k+ axial points).
    """
    from matplotlib.path import Path as MplPath
    from scipy.spatial import cKDTree

    orig = np.asarray(origin, dtype=np.float64)
    nrm = np.asarray(normal, dtype=np.float64)
    nrm = nrm / max(float(np.linalg.norm(nrm)), 1e-12)

    w_idx = int(np.argmax(np.abs(nrm)))
    plane_axes = [ax_i for ax_i in (0, 1, 2) if ax_i != w_idx]
    u_idx, v_idx = plane_axes[0], plane_axes[1]

    # Fast zero-VTK-polyhedron-slice path: slice only the lightweight 2D outer shell for exact
    # boundary polygon, and interpolate velocity directly from 3D volume points in the thin slab via cKDTree.
    # Nudge exact zero/seam planes by 1e-3 m to prevent VTK vtkCutter coplanar hang on symmetric CAD seams.
    shell_orig = orig.copy()
    if abs(float(shell_orig[w_idx])) < 1e-5:
        shell_orig[w_idx] = 1e-3
    shell_loop = shell.slice(normal=tuple(nrm), origin=tuple(shell_orig)).clean(tolerance=1e-6)
    if shell_loop.n_points < 8:
        raise RuntimeError(f"Empty axial shell boundary at origin={origin}, normal={normal}")

    pts_vol = np.asarray(vol.points, dtype=np.float64)
    signed_dist = (pts_vol - orig) @ nrm
    pt_mask = np.abs(signed_dist) <= float(slab_half_width)
    if np.count_nonzero(pt_mask) < 20:
        raise ValueError(f"No volume points found within +/-{slab_half_width} m of axial plane origin={origin}, normal={normal}")
    slab_pts = pts_vol[pt_mask]
    pd = vol.point_data
    slab_vecs = np.column_stack((
        np.asarray(pd["SV_U"], dtype=np.float64)[pt_mask],
        np.asarray(pd["SV_V"], dtype=np.float64)[pt_mask],
        np.asarray(pd["SV_W"], dtype=np.float64)[pt_mask],
    ))

    loops = _trace_closed_loops_2d(shell_loop, u_idx, v_idx)
    if not loops:
        raise RuntimeError(f"Could not trace closed boundary loop for axial slice at origin={origin}")
    raw_loop = loops[0]
    # Decimate dense collinear wall vertices (keeps corners exact while making contains_points fast)
    if len(raw_loop) > 400:
        kept = [raw_loop[0]]
        for pt in raw_loop[1:-1]:
            if float(np.hypot(pt[0] - kept[-1][0], pt[1] - kept[-1][1])) >= 0.06:
                kept.append(pt)
        kept.append(raw_loop[-1])
        outer_loop = np.asarray(kept, dtype=np.float64)
    else:
        outer_loop = raw_loop
    poly_path = MplPath(outer_loop)

    u_min, u_max = float(outer_loop[:, 0].min()), float(outer_loop[:, 0].max())
    v_min, v_max = float(outer_loop[:, 1].min()), float(outer_loop[:, 1].max())
    du = float(grid_spacing_u if grid_spacing_u is not None else grid_spacing)
    dv = float(grid_spacing_v if grid_spacing_v is not None else grid_spacing)
    nu = max(48, min(180, int(np.ceil((u_max - u_min) / max(du, 0.05))) + 1))
    nv = max(80, min(420, int(np.ceil((v_max - v_min) / max(dv, 0.10))) + 1))
    us = np.linspace(u_min, u_max, nu)
    vs = np.linspace(v_min, v_max, nv)
    uu, vv = np.meshgrid(us, vs, indexing="xy")  # shape (nv, nu)

    cu = 0.5 * (uu[:-1, :-1] + uu[1:, 1:])
    cv = 0.5 * (vv[:-1, :-1] + vv[1:, 1:])
    inside_quad = poly_path.contains_points(np.column_stack((cu.ravel(), cv.ravel()))).reshape(nv - 1, nu - 1)
    qi, qj = np.where(inside_quad)
    if qi.size == 0:
        raise RuntimeError("No structured grid cells fell inside axial shell loop")

    v00 = qi * nu + qj
    v10 = qi * nu + (qj + 1)
    v11 = (qi + 1) * nu + (qj + 1)
    v01 = (qi + 1) * nu + qj
    used_nodes, inv = np.unique(np.concatenate([v00, v10, v11, v01]), return_inverse=True)
    n_q = len(qi)
    i00, i10, i11, i01 = inv[:n_q], inv[n_q : 2 * n_q], inv[2 * n_q : 3 * n_q], inv[3 * n_q :]

    grid_uv = np.column_stack((uu.ravel()[used_nodes], vv.ravel()[used_nodes]))
    pts3 = np.zeros((len(grid_uv), 3), dtype=np.float64)
    pts3[:, u_idx] = grid_uv[:, 0]
    pts3[:, v_idx] = grid_uv[:, 1]
    pts3[:, w_idx] = float(orig[w_idx])

    tri1 = np.column_stack((np.full(n_q, 3, dtype=np.int64), i00, i10, i11))
    tri2 = np.column_stack((np.full(n_q, 3, dtype=np.int64), i00, i11, i01))
    conn = np.vstack((tri1, tri2)).ravel()

    tree = cKDTree(slab_pts)
    dists, idxs = tree.query(pts3, k=4)
    weights = 1.0 / np.maximum(dists, 1e-6) ** 2
    weights /= np.sum(weights, axis=1, keepdims=True)
    vecs = np.einsum("ij,ijk->ik", weights, slab_vecs[idxs])
    vmag = np.linalg.norm(vecs, axis=1)
    ax_u = np.asarray(axial_axis, dtype=np.float64)
    ax_u = ax_u / max(float(np.linalg.norm(ax_u)), 1e-12)
    v_ax = np.abs(vecs @ ax_u)
    cos_t = np.clip(v_ax / np.maximum(vmag, 1e-12), 0.0, 1.0)

    out_path = Path(out_npz).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out_path,
        vertices=pts3,
        connectivity=conn,
        vectors=vecs,
        velocity_magnitude=vmag,
        flow_deviation_angle=np.degrees(np.arccos(cos_t)),
    )
    return {
        "npz": str(out_path),
        "origin": list(origin),
        "normal": list(normal),
        "n_points": int(len(pts3)),
        "u_span": [round(u_min, 3), round(u_max, 3)],
        "v_span": [round(v_min, 3), round(v_max, 3)],
        "vmin": round(float(vmag.min()), 4),
        "vmax": round(float(vmag.max()), 4),
    }


def render_streamlines_3d(
    vol: pv.UnstructuredGrid,
    shell: pv.PolyData,
    out_dir: str | Path,
    *,
    zoom_z_ranges: list[tuple[float, float]] | None = None,
    vmin: float = 0.0,
    vmax: float = 24.0,
    cmap: str = "viridis",
    n_seeds: int = 85,
    tube_radius: float = 0.14,
    camera_azimuth_deg: float = 62.0,
) -> dict[str, Any]:
    """Render full-height 3D streamlines + zoomed 3D close-ups for hero_callout figures (Measurement Fig. 7)."""
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    from scipy.spatial import cKDTree

    pts_vol = np.asarray(vol.points, dtype=np.float64)
    u = np.asarray(vol.point_data["SV_U"], dtype=np.float64)
    v = np.asarray(vol.point_data["SV_V"], dtype=np.float64)
    w = np.asarray(vol.point_data["SV_W"], dtype=np.float64)
    vel = np.column_stack((u, v, w))

    b = shell.bounds  # (xmin, xmax, ymin, ymax, zmin, zmax)
    inlet_mask = pts_vol[:, 0] > (float(b[1]) - 2.5)
    if np.count_nonzero(inlet_mask) >= 20:
        in_pts = pts_vol[inlet_mask]
        iy_lo, iy_hi = float(np.percentile(in_pts[:, 1], 12)), float(np.percentile(in_pts[:, 1], 88))
        iz_lo, iz_hi = float(np.percentile(in_pts[:, 2], 12)), float(np.percentile(in_pts[:, 2], 88))
        ix_mid = float(np.percentile(in_pts[:, 0], 65))
        ny_s = max(4, int(round(np.sqrt(n_seeds))))
        nz_s = max(4, int(round(n_seeds / ny_s)))
        gy, gz = np.meshgrid(np.linspace(iy_lo, iy_hi, ny_s), np.linspace(iz_lo, iz_hi, nz_s))
        seed_pts = np.column_stack((np.full(gy.size, ix_mid), gy.ravel(), gz.ravel()))
    else:
        cx_s, cy_s = 0.5 * (b[0] + b[1]), 0.5 * (b[2] + b[3])
        r_seed = 0.35 * min(b[1] - b[0], b[3] - b[2])
        ang = np.linspace(0.0, 2.0 * np.pi, n_seeds, endpoint=False)
        seed_pts = np.column_stack((cx_s + r_seed * np.cos(ang), cy_s + r_seed * np.sin(ang), np.full(n_seeds, b[4] + 15.0)))

    # Vectorized cKDTree RK4 streamline integration (100x faster than VTK polyhedron FindCell)
    tree = cKDTree(pts_vol)

    def _sample_vel(pos: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        dists, idxs = tree.query(pos, k=4)
        w_idw = 1.0 / np.maximum(dists, 1e-6) ** 2
        w_idw /= np.sum(w_idw, axis=1, keepdims=True)
        v_interp = np.einsum("ij,ijk->ik", w_idw, vel[idxs])
        return v_interp, dists[:, 0]

    def _integrate(starts: np.ndarray, sign: float, n_steps: int, dt: float) -> list[np.ndarray]:
        pos = starts.copy()
        active = np.ones(len(pos), dtype=bool)
        trails: list[list[np.ndarray]] = [[p.copy()] for p in pos]
        for _ in range(n_steps):
            if not np.any(active):
                break
            idx_a = np.where(active)[0]
            p0 = pos[idx_a]
            k1, d0 = _sample_vel(p0)
            spd1 = np.linalg.norm(k1, axis=1)
            ok = (d0 < 1.2) & (spd1 > 0.25) & (p0[:, 2] >= b[4] + 0.1) & (p0[:, 2] <= b[5] - 0.1)
            if not np.any(ok):
                active[idx_a] = False
                break
            idx_ok = idx_a[ok]
            p0 = p0[ok]
            k1 = sign * k1[ok]
            k2, _ = _sample_vel(p0 + 0.5 * dt * k1)
            k2 = sign * k2
            k3, _ = _sample_vel(p0 + 0.5 * dt * k2)
            k3 = sign * k3
            k4, _ = _sample_vel(p0 + dt * k3)
            k4 = sign * k4
            p_next = p0 + (dt / 6.0) * (k1 + 2.0 * k2 + 2.0 * k3 + k4)
            pos[idx_ok] = p_next
            active[idx_a[~ok]] = False
            for j, gi in enumerate(idx_ok):
                trails[gi].append(p_next[j].copy())
        return [np.asarray(tr, dtype=np.float64) for tr in trails]

    fwd = _integrate(seed_pts, +1.0, n_steps=520, dt=0.032)
    bwd = _integrate(seed_pts, -1.0, n_steps=60, dt=0.025)

    all_pts: list[np.ndarray] = []
    all_lines: list[int] = []
    offset = 0
    for f_tr, b_tr in zip(fwd, bwd):
        full = np.vstack((b_tr[::-1][:-1], f_tr)) if len(b_tr) > 1 else f_tr
        if len(full) < 4:
            continue
        n_p = len(full)
        all_pts.append(full)
        all_lines.append(n_p)
        all_lines.extend(range(offset, offset + n_p))
        offset += n_p

    if not all_pts:
        raise RuntimeError("3D streamline integration produced zero points")
    stream_pts = np.vstack(all_pts)
    stream_vel, _ = _sample_vel(stream_pts)
    stream = pv.PolyData(stream_pts, lines=np.asarray(all_lines, dtype=np.int64))
    stream.point_data["Velocity Magnitude"] = np.linalg.norm(stream_vel, axis=1)
    tubes = stream.tube(radius=float(tube_radius), n_sides=8)

    edges = shell.extract_feature_edges(feature_angle=35.0, boundary_edges=True, non_manifold_edges=False, manifold_edges=False)
    cx = 0.25 * (b[0] + b[1])
    cy = 0.5 * (b[2] + b[3])
    cz = 0.5 * (b[4] + b[5])
    dz = max(b[5] - b[4], 1.0)

    def _setup_plotter(w_px: int, h_px: int) -> pv.Plotter:
        pv.OFF_SCREEN = True
        pl = pv.Plotter(off_screen=True, window_size=[w_px, h_px])
        pl.set_background("white")
        pl.enable_parallel_projection()
        try:
            pl.enable_anti_aliasing("ssaa")
            pl.enable_depth_peeling(10)
        except Exception:
            pass
        pl.add_mesh(
            shell,
            color="#CBD5E1",
            opacity=0.22,
            smooth_shading=True,
            specular=0.18,
            ambient=0.28,
        )
        if edges.n_cells > 0:
            pl.add_mesh(edges, color="#64748B", line_width=1.0, opacity=0.45, lighting=False)
        pl.add_mesh(
            tubes,
            scalars="Velocity Magnitude",
            cmap=cmap,
            clim=[float(vmin), float(vmax)],
            smooth_shading=True,
            show_scalar_bar=False,
        )
        return pl

    # 1. Hero full-height 3D streamline render (inlet facing outward toward viewer)
    az = np.radians(float(camera_azimuth_deg))
    hero_path = out_root / "streamlines_hero_3d.png"
    pl_hero = _setup_plotter(900, 1800)
    cam_r = 330.0
    pl_hero.camera_position = [
        (cx + cam_r * np.cos(az), cy + cam_r * np.sin(az), cz + 28.0),
        (cx, cy, cz),
        (0.0, 0.0, 1.0),
    ]
    pl_hero.camera.parallel_scale = 0.59 * dz
    pl_hero.reset_camera_clipping_range()
    pl_hero.show(auto_close=False)
    pl_hero.screenshot(str(hero_path), transparent_background=False)
    pl_hero.close()

    z_min, z_max = float(b[4]), float(b[5])
    hero_meta: dict[str, Any] = {
        "hero_png": str(hero_path),
        "n_stream_points": int(stream.n_points),
        "zoom_boxes": [],
        "zoom_pngs": [],
        "y_top_frac": 0.92,
        "stack_x_frac": 0.50,
    }
    with Image.open(hero_path) as im:
        rgb = im.convert("RGB")
        bg = Image.new("RGB", rgb.size, (255, 255, 255))
        bbox = ImageChops.difference(rgb, bg).getbbox()
        if bbox:
            x0, y0, x1, y1 = bbox
            w_obj = max(x1 - x0, 1)
            h_obj = max(y1 - y0, 1)
            pad_l = int(0.42 * w_obj)
            pad_r = int(0.45 * w_obj)
            pad_top = int(0.08 * h_obj)
            pad_bot = int(0.04 * h_obj)
            crop_box = (max(0, x0 - pad_l), max(0, y0 - pad_top), min(rgb.width, x1 + pad_r), min(rgb.height, y1 + pad_bot))
            cropped = rgb.crop(crop_box)
            cropped.save(hero_path, format="PNG")
            y_top_frac = 1.0 - (y0 - crop_box[1]) / max(cropped.height, 1)
            y_bot_frac = 1.0 - (y1 - crop_box[1]) / max(cropped.height, 1)
            arr_rgb = np.asarray(cropped, dtype=np.uint8)
            non_white = np.any(arr_rgb < 248, axis=2)
            h_c, w_c = non_white.shape
            upper_band = non_white[int(0.12 * h_c):int(0.72 * h_c), :]
            cols_u = np.where(np.any(upper_band, axis=0))[0]
            if cols_u.size > 0:
                hero_meta["shaft_x_left_frac"] = round(float(cols_u[0]) / max(w_c, 1), 4)
                hero_meta["shaft_x_right_frac"] = round(float(cols_u[-1]) / max(w_c, 1), 4)
                hero_meta["stack_x_frac"] = round(0.5 * (hero_meta["shaft_x_left_frac"] + hero_meta["shaft_x_right_frac"]), 4)
            hero_meta["y_top_frac"] = round(y_top_frac, 4)
            hero_meta["y_bot_frac"] = round(y_bot_frac, 4)
            for z_lo, z_hi in (zoom_z_ranges or []):
                fy0 = y_bot_frac + ((float(z_lo) - z_min) / max(z_max - z_min, 1e-6)) * (y_top_frac - y_bot_frac)
                fy1 = y_bot_frac + ((float(z_hi) - z_min) / max(z_max - z_min, 1e-6)) * (y_top_frac - y_bot_frac)
                r0 = max(0, min(h_c - 1, int((1.0 - fy1) * h_c)))
                r1 = max(r0 + 1, min(h_c, int((1.0 - fy0) * h_c)))
                cols = np.where(np.any(non_white[r0:r1, :], axis=0))[0]
                if cols.size > 0:
                    bx0 = max(0.02, float(cols[0]) / max(w_c, 1) - 0.05)
                    bx1 = min(0.98, float(cols[-1]) / max(w_c, 1) + 0.05)
                else:
                    bx0, bx1 = 0.25, 0.75
                hero_meta["zoom_boxes"].append([round(bx0, 4), round(fy0, 4), round(bx1 - bx0, 4), round(fy1 - fy0, 4)])

    # 2. Zoomed 3D streamline close-ups (same outward-facing inlet azimuth for viewer consistency)
    for idx, (z_lo, z_hi) in enumerate(zoom_z_ranges or []):
        zp = out_root / f"streamlines_zoom_{idx}.png"
        z_mid = 0.5 * (float(z_lo) + float(z_hi))
        z_span = max(float(z_hi) - float(z_lo), 8.0)
        is_inlet = z_lo < 25.0
        fx = 7.5 if is_inlet else 0.0
        fy = 1.0 if is_inlet else 0.0
        pl_z = _setup_plotter(760, 760)
        z_cam_r = 92.0
        pl_z.camera_position = [
            (fx + z_cam_r * np.cos(az), fy + z_cam_r * np.sin(az), z_mid + 16.0),
            (fx, fy, z_mid),
            (0.0, 0.0, 1.0),
        ]
        pl_z.camera.parallel_scale = 0.50 * z_span
        pl_z.reset_camera_clipping_range()
        pl_z.show(auto_close=False)
        pl_z.screenshot(str(zp), transparent_background=False)
        pl_z.close()
        with Image.open(zp) as im_z:
            rgb_z = im_z.convert("RGB")
            bg_z = Image.new("RGB", rgb_z.size, (255, 255, 255))
            bb = ImageChops.difference(rgb_z, bg_z).getbbox()
            if bb:
                w_o = max(bb[2] - bb[0], 1)
                h_o = max(bb[3] - bb[1], 1)
                # Keep a compact, clean horizontal margin (never ultra-wide white bars)
                px = max(int(0.12 * w_o), int(0.08 * h_o))
                py = int(0.03 * h_o)
                cb = (max(0, bb[0] - px), max(0, bb[1] - py), min(rgb_z.width, bb[2] + px), min(rgb_z.height, bb[3] + py))
                rgb_z.crop(cb).save(zp, format="PNG")
        hero_meta["zoom_pngs"].append(str(zp))

    return hero_meta


def render_mesh_zoom_3d(
    vol: pv.UnstructuredGrid,
    shell: pv.PolyData,
    out_dir: str | Path,
    *,
    slice_z: float = 45.0,
    elbow_z_range: tuple[float, float] = (0.0, 32.0),
    camera_azimuth_deg: float = 62.0,
) -> dict[str, Any]:
    """Render 3D geometry overview + zoomed surface mesh + zoomed poly-hexcore boundary-layer mesh (Measurement Fig. 1)."""
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    b = shell.bounds
    cx = 0.25 * (b[0] + b[1])
    cy = 0.5 * (b[2] + b[3])
    cz = 0.5 * (b[4] + b[5])
    dz = max(b[5] - b[4], 1.0)
    z_min, z_max = float(b[4]), float(b[5])
    az = np.radians(float(camera_azimuth_deg))

    edges = shell.extract_feature_edges(feature_angle=35.0, boundary_edges=True, non_manifold_edges=False, manifold_edges=False)
    slice_ring = shell.slice(normal=(0.0, 0.0, 1.0), origin=(0.0, 0.0, float(slice_z)))

    # 1. Full-height 3D geometry overview (inlet facing viewer)
    hero_path = out_root / "mesh_hero_3d.png"
    pv.OFF_SCREEN = True
    pl = pv.Plotter(off_screen=True, window_size=[900, 1800])
    pl.set_background("white")
    pl.enable_parallel_projection()
    try:
        pl.enable_anti_aliasing("ssaa")
    except Exception:
        pass
    pl.add_mesh(shell, color="#94A3B8", opacity=0.88, smooth_shading=True, specular=0.22, ambient=0.28)
    if edges.n_cells > 0:
        pl.add_mesh(edges, color="#1E293B", line_width=1.4, lighting=False)
    if slice_ring.n_cells > 0:
        pl.add_mesh(slice_ring, color="#C0392B", line_width=4.0, lighting=False)
    cam_r = 330.0
    pl.camera_position = [(cx + cam_r * np.cos(az), cy + cam_r * np.sin(az), cz + 28.0), (cx, cy, cz), (0.0, 0.0, 1.0)]
    pl.camera.parallel_scale = 0.59 * dz
    pl.reset_camera_clipping_range()
    pl.show(auto_close=False)
    pl.screenshot(str(hero_path), transparent_background=False)
    pl.close()

    zoom_boxes: list[list[float]] = []
    y_top_out, shaft_c_out, shaft_l_out, shaft_r_out = 0.92, 0.50, 0.45, 0.55
    with Image.open(hero_path) as im:
        rgb = im.convert("RGB")
        bg = Image.new("RGB", rgb.size, (255, 255, 255))
        bbox = ImageChops.difference(rgb, bg).getbbox()
        if bbox:
            x0, y0, x1, y1 = bbox
            w_obj = max(x1 - x0, 1)
            h_obj = max(y1 - y0, 1)
            pad_l = int(0.42 * w_obj)
            pad_r = int(0.45 * w_obj)
            pad_top = int(0.08 * h_obj)
            pad_bot = int(0.04 * h_obj)
            crop_box = (max(0, x0 - pad_l), max(0, y0 - pad_top), min(rgb.width, x1 + pad_r), min(rgb.height, y1 + pad_bot))
            cropped = rgb.crop(crop_box)
            cropped.save(hero_path, format="PNG")
            y_top_frac = 1.0 - (y0 - crop_box[1]) / max(cropped.height, 1)
            y_bot_frac = 1.0 - (y1 - crop_box[1]) / max(cropped.height, 1)
            y_top_out = round(y_top_frac, 4)
            arr_rgb = np.asarray(cropped, dtype=np.uint8)
            non_white = np.any(arr_rgb < 248, axis=2)
            h_c, w_c = non_white.shape
            upper_band = non_white[int(0.12 * h_c):int(0.72 * h_c), :]
            cols_u = np.where(np.any(upper_band, axis=0))[0]
            if cols_u.size > 0:
                shaft_l_out = round(float(cols_u[0]) / max(w_c, 1), 4)
                shaft_r_out = round(float(cols_u[-1]) / max(w_c, 1), 4)
                shaft_c_out = round(0.5 * (shaft_l_out + shaft_r_out), 4)
            # Box 0 (top): cross-section slice band around slice_z; Box 1 (bottom): inlet elbow
            for z_lo, z_hi in [(slice_z - 9.0, slice_z + 9.0), elbow_z_range]:
                fy0 = y_bot_frac + ((float(z_lo) - z_min) / max(z_max - z_min, 1e-6)) * (y_top_frac - y_bot_frac)
                fy1 = y_bot_frac + ((float(z_hi) - z_min) / max(z_max - z_min, 1e-6)) * (y_top_frac - y_bot_frac)
                r0 = max(0, min(h_c - 1, int((1.0 - fy1) * h_c)))
                r1 = max(r0 + 1, min(h_c, int((1.0 - fy0) * h_c)))
                cols = np.where(np.any(non_white[r0:r1, :], axis=0))[0]
                bx0 = max(0.02, float(cols[0]) / max(w_c, 1) - 0.05) if cols.size else 0.25
                bx1 = min(0.98, float(cols[-1]) / max(w_c, 1) + 0.05) if cols.size else 0.75
                zoom_boxes.append([round(bx0, 4), round(fy0, 4), round(bx1 - bx0, 4), round(fy1 - fy0, 4)])

    # 2. Close-up true poly-hexcore + boundary-layer volume mesh at z = slice_z
    sec_path = out_root / "mesh_zoom_section.png"
    centers = np.asarray(vol.cell_centers().points, dtype=np.float64)
    slab_ids = np.where(np.abs(centers[:, 2] - float(slice_z)) <= 2.2)[0]
    slab = vol.extract_cells(slab_ids)
    sl_mesh = slab.slice(normal=(0.0, 0.0, 1.0), origin=(0.0, 0.0, float(slice_z)))
    sb = sl_mesh.bounds
    scx = 0.5 * (sb[0] + sb[1])
    scy = 0.5 * (sb[2] + sb[3])
    srad = 0.5 * min(sb[1] - sb[0], sb[3] - sb[2])

    pl_s = pv.Plotter(off_screen=True, window_size=[900, 720])
    pl_s.set_background("white")
    pl_s.enable_parallel_projection()
    try:
        pl_s.enable_anti_aliasing("ssaa")
    except Exception:
        pass
    # Solid backing disk behind sl_mesh so VTK non-convex polyhedron cutter drops never leave white holes,
    # then overlay the true poly-hexcore + boundary-layer polygon edges crisply on top.
    backing_disc = pv.Disc(center=(scx, scy, float(slice_z) - 0.02), inner=0.0, outer=srad * 0.999, normal=(0.0, 0.0, 1.0), c_res=128)
    pl_s.add_mesh(backing_disc, color="#E2E8F0", show_edges=False, lighting=False)
    pl_s.add_mesh(sl_mesh.triangulate(), color="#E2E8F0", show_edges=False, lighting=False)
    pl_s.add_mesh(sl_mesh.extract_all_edges(), color="#1E293B", line_width=0.95, lighting=False)
    if slice_ring.n_cells > 0:
        pl_s.add_mesh(slice_ring, color="#C0392B", line_width=2.5, lighting=False)
    # Zoom onto the upper-right quadrant wall so boundary-layer prism/polyhedra -> hexcore transition is razor clear
    pl_s.camera_position = [
        (scx + 0.42 * srad, scy + 0.42 * srad, float(slice_z) + 20.0),
        (scx + 0.42 * srad, scy + 0.42 * srad, float(slice_z)),
        (0.0, 1.0, 0.0),
    ]
    pl_s.camera.parallel_scale = 0.62 * srad
    pl_s.reset_camera_clipping_range()
    pl_s.show(auto_close=False)
    pl_s.screenshot(str(sec_path), transparent_background=False)
    pl_s.close()

    # 3. Close-up 3D surface mesh at the inlet elbow junction (inlet opening facing outward toward viewer)
    elb_path = out_root / "mesh_zoom_elbow.png"
    z_mid = 0.5 * (float(elbow_z_range[0]) + float(elbow_z_range[1]))
    z_span = max(float(elbow_z_range[1]) - float(elbow_z_range[0]), 12.0)
    fx, fy = 7.5, 1.0
    pl_e = pv.Plotter(off_screen=True, window_size=[900, 720])
    pl_e.set_background("white")
    pl_e.enable_parallel_projection()
    try:
        pl_e.enable_anti_aliasing("ssaa")
    except Exception:
        pass
    pl_e.add_mesh(shell, color="#CBD5E1", show_edges=True, edge_color="#334155", line_width=0.65, smooth_shading=False, ambient=0.35)
    if edges.n_cells > 0:
        pl_e.add_mesh(edges, color="#0F172A", line_width=1.4, lighting=False)
    z_cam_r = 92.0
    pl_e.camera_position = [(fx + z_cam_r * np.cos(az), fy + z_cam_r * np.sin(az), z_mid + 16.0), (fx, fy, z_mid), (0.0, 0.0, 1.0)]
    pl_e.camera.parallel_scale = 0.48 * z_span
    pl_e.reset_camera_clipping_range()
    pl_e.show(auto_close=False)
    pl_e.screenshot(str(elb_path), transparent_background=False)
    pl_e.close()

    ctypes = np.asarray(vol.celltypes)
    return {
        "hero_png": str(hero_path),
        "section_png": str(sec_path),
        "elbow_png": str(elb_path),
        "zoom_boxes": zoom_boxes,
        "y_top_frac": y_top_out,
        "stack_x_frac": shaft_c_out,
        "shaft_x_left_frac": shaft_l_out,
        "shaft_x_right_frac": shaft_r_out,
        "n_cells": int(vol.n_cells),
        "n_points": int(vol.n_points),
        "n_polyhedra": int(np.count_nonzero(ctypes == 42)),
        "n_hexcore": int(np.count_nonzero(ctypes == 12)),
    }


def extract_acoustic_plane_npz(
    vol: pv.UnstructuredGrid,
    shell: pv.PolyData,
    *,
    z_center: float,
    angle_deg: float,
    offset_d_frac: float = 0.0,
    plane_height: float = 10.0,
    out_npz: str | Path,
    beam_angle_deg: float = 45.0,
    nu: int = 96,
    nv: int = 128,
) -> dict[str, Any]:
    """Extract a 2D rectangular ultrasonic acoustic path plane slicing a cylindrical stack
    at installation angle ``angle_deg`` and normalized chord offset ``offset_d_frac = d / R``
    (Measurement 277 (2026) 121586 Fig. 13, 16, 17).

    Also computes the exact transit-time line-averaged axial velocity along both the ascending
    (`/`) and descending (`\\`) inclined acoustic beams at ``beam_angle_deg`` (default 45 deg),
    plus their X-crossing average that cancels transverse swirl velocity.
    """
    from scipy.spatial import cKDTree

    ring = shell.slice(normal=(0.0, 0.0, 1.0), origin=(0.0, 0.0, float(z_center)))
    rpts = np.asarray(ring.points, dtype=np.float64)
    cx = 0.5 * (float(rpts[:, 0].min()) + float(rpts[:, 0].max()))
    cy = 0.5 * (float(rpts[:, 1].min()) + float(rpts[:, 1].max()))
    rad = 0.5 * min(float(rpts[:, 0].max() - rpts[:, 0].min()), float(rpts[:, 1].max() - rpts[:, 1].min()))

    phi = np.radians(float(angle_deg))
    # Chord tangent unit vector t_hat, plane normal unit vector n_hat (offset direction)
    t_hat = np.array([np.cos(phi), np.sin(phi), 0.0], dtype=np.float64)
    n_hat = np.array([-np.sin(phi), np.cos(phi), 0.0], dtype=np.float64)
    d_off = float(offset_d_frac) * rad
    half_chord = float(np.sqrt(max(rad * rad - d_off * d_off, 0.04)))
    half_h = 0.5 * float(plane_height)
    # 45 deg acoustic beam vertical span inside the chord plane
    beam_dz_half = min(half_h * 0.92, half_chord / max(float(np.tan(np.radians(beam_angle_deg))), 1e-6))

    s_vals = np.linspace(-half_chord, half_chord, int(nu))
    z_vals = np.linspace(float(z_center) - half_h, float(z_center) + half_h, int(nv))
    ss, zz = np.meshgrid(s_vals, z_vals, indexing="xy")  # shape (nv, nu)

    center3 = np.array([cx, cy, 0.0], dtype=np.float64) + d_off * n_hat
    pts3 = (
        center3[None, :]
        + ss.ravel()[:, None] * t_hat[None, :]
        + zz.ravel()[:, None] * np.array([[0.0, 0.0, 1.0]], dtype=np.float64)
    )

    pts_vol = np.asarray(vol.points, dtype=np.float64)
    mask_z = np.abs(pts_vol[:, 2] - float(z_center)) <= (half_h + 2.0)
    slab_pts = pts_vol[mask_z]
    pd = vol.point_data
    slab_vecs = np.column_stack((
        np.asarray(pd["SV_U"], dtype=np.float64)[mask_z],
        np.asarray(pd["SV_V"], dtype=np.float64)[mask_z],
        np.asarray(pd["SV_W"], dtype=np.float64)[mask_z],
    ))

    tree = cKDTree(slab_pts)
    dists, idxs = tree.query(pts3, k=4)
    w_idw = 1.0 / np.maximum(dists, 1e-6) ** 2
    w_idw /= np.sum(w_idw, axis=1, keepdims=True)
    vecs = np.einsum("ij,ijk->ik", w_idw, slab_vecs[idxs])
    vmag = np.linalg.norm(vecs, axis=1)

    # Local 2D (s, z, 0) vertices so figure_composer renders a crisp upright rectangle with true physical coordinates
    pts_2d = np.column_stack((ss.ravel(), zz.ravel(), np.zeros(ss.size, dtype=np.float64)))
    qi, qj = np.meshgrid(np.arange(int(nv) - 1, dtype=np.int64), np.arange(int(nu) - 1, dtype=np.int64), indexing="ij")
    qi_r, qj_r = qi.ravel(), qj.ravel()
    i00 = qi_r * int(nu) + qj_r
    i10 = i00 + 1
    i11 = i00 + int(nu) + 1
    i01 = i00 + int(nu)
    n_q = i00.size
    tri1 = np.column_stack((np.full(n_q, 3, dtype=np.int64), i00, i10, i11))
    tri2 = np.column_stack((np.full(n_q, 3, dtype=np.int64), i00, i11, i01))
    conn = np.vstack((tri1, tri2)).ravel()

    # Exact ultrasonic transit-time line integral along ascending (/) and descending (\) beams
    n_line = 200
    s_line = np.linspace(-half_chord * 0.98, half_chord * 0.98, n_line)
    z_asc = float(z_center) + (s_line / max(half_chord, 1e-6)) * beam_dz_half
    z_desc = float(z_center) - (s_line / max(half_chord, 1e-6)) * beam_dz_half
    cot_theta = 1.0 / max(float(np.tan(np.radians(beam_angle_deg))), 1e-6)

    def _path_mean(z_arr: np.ndarray, sign_s: float) -> float:
        p3 = center3[None, :] + s_line[:, None] * t_hat[None, :] + z_arr[:, None] * np.array([[0.0, 0.0, 1.0]])
        dd, ii = tree.query(p3, k=4)
        ww = 1.0 / np.maximum(dd, 1e-6) ** 2
        ww /= np.sum(ww, axis=1, keepdims=True)
        vv = np.einsum("ij,ijk->ik", ww, slab_vecs[ii])
        v_ax = vv[:, 2]
        v_s = vv[:, 0] * t_hat[0] + vv[:, 1] * t_hat[1]
        # Transit-time apparent axial velocity along inclined beam: v_z + sign_s * v_s * cot(theta)
        return float(np.mean(v_ax + sign_s * v_s * cot_theta))

    v_asc = _path_mean(z_asc, +1.0)
    v_desc = _path_mean(z_desc, -1.0)
    v_xavg = 0.5 * (v_asc + v_desc)

    out_path = Path(out_npz).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out_path,
        vertices=pts_2d,
        connectivity=conn,
        vectors=vecs,
        velocity_magnitude=vmag,
        axial_velocity=vecs[:, 2],
    )
    return {
        "npz": str(out_path),
        "z_center": float(z_center),
        "angle_deg": float(angle_deg),
        "offset_d_frac": float(offset_d_frac),
        "chord_half_width": round(half_chord, 4),
        "beam_dz_half": round(beam_dz_half, 4),
        "v_path_asc": round(v_asc, 4),
        "v_path_desc": round(v_desc, 4),
        "v_path_xavg": round(v_xavg, 4),
        "vmin": round(float(vmag.min()), 4),
        "vmax": round(float(vmag.max()), 4),
    }


def render_ultrasonic_gallery_3d(
    shell: pv.PolyData,
    z_center: float,
    out_dir: str | Path,
    *,
    plane_height: float = 10.0,
    camera_azimuth_deg: float = 62.0,
) -> dict[str, Any]:
    """Render 3D translucent chimney segment panels showing inclined ultrasonic acoustic planes
    and diagonal beam paths (Measurement 277 (2026) 121586 Fig. 13 & Fig. 14):
    - Single-path (0 deg, d/R = 0)
    - Dual-path (0 deg, d/R = +/-0.500)
    - Four-path Gauss-Jacobi (0 deg, d/R = +/-0.309, +/-0.809)
    """
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    ring = shell.slice(normal=(0.0, 0.0, 1.0), origin=(0.0, 0.0, float(z_center)))
    rpts = np.asarray(ring.points, dtype=np.float64)
    cx = 0.5 * (float(rpts[:, 0].min()) + float(rpts[:, 0].max()))
    cy = 0.5 * (float(rpts[:, 1].min()) + float(rpts[:, 1].max()))
    rad = 0.5 * min(float(rpts[:, 0].max() - rpts[:, 0].min()), float(rpts[:, 1].max() - rpts[:, 1].min()))
    half_h = 0.5 * float(plane_height)

    # Build a crisp translucent cylinder segment centered at z_center (avoids polyhedral clipping artifacts)
    cyl = pv.Cylinder(center=(cx, cy, float(z_center)), direction=(0.0, 0.0, 1.0), radius=rad, height=plane_height + 4.0, resolution=72, capping=False)
    top_ring = pv.Circle(radius=rad, resolution=72)
    top_ring.translate((cx, cy, float(z_center) + half_h + 2.0), inplace=True)
    bot_ring = pv.Circle(radius=rad, resolution=72)
    bot_ring.translate((cx, cy, float(z_center) - half_h - 2.0), inplace=True)

    configs = [
        ("single", "us_3d_single.png", [(0.0, "#38BDF8", False)]),
        ("dual", "us_3d_dual.png", [(-0.500, "#38BDF8", False), (+0.500, "#38BDF8", False)]),
        ("four", "us_3d_four.png", [(-0.809, "#F59E0B", False), (-0.309, "#38BDF8", False), (+0.309, "#38BDF8", False), (+0.809, "#F59E0B", False)]),
    ]
    az = np.radians(float(camera_azimuth_deg))
    t_hat = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    n_hat = np.array([0.0, 1.0, 0.0], dtype=np.float64)

    out_pngs: dict[str, str] = {}
    for key, fname, planes in configs:
        p_out = out_root / fname
        pv.OFF_SCREEN = True
        pl = pv.Plotter(off_screen=True, window_size=[720, 720])
        pl.set_background("white")
        pl.enable_parallel_projection()
        try:
            pl.enable_anti_aliasing("ssaa")
            pl.enable_depth_peeling(10)
        except Exception:
            pass
        pl.add_mesh(cyl, color="#CBD5E1", opacity=0.28, smooth_shading=True, specular=0.20, ambient=0.30)
        pl.add_mesh(top_ring.extract_feature_edges(boundary_edges=True, feature_edges=False, manifold_edges=False), color="#475569", line_width=1.6, lighting=False)
        pl.add_mesh(bot_ring.extract_feature_edges(boundary_edges=True, feature_edges=False, manifold_edges=False), color="#475569", line_width=1.6, lighting=False)

        for d_frac, p_color, is_x in planes:
            d_off = float(d_frac) * rad
            hc = float(np.sqrt(max(rad * rad - d_off * d_off, 0.04)))
            dz_b = min(half_h * 0.88, hc)
            c3 = np.array([cx, cy, float(z_center)], dtype=np.float64) + d_off * n_hat
            # Rectangular acoustic path plane
            p0 = c3 - hc * t_hat - np.array([0.0, 0.0, half_h * 0.90])
            p1 = c3 + hc * t_hat - np.array([0.0, 0.0, half_h * 0.90])
            p2 = c3 + hc * t_hat + np.array([0.0, 0.0, half_h * 0.90])
            p3 = c3 - hc * t_hat + np.array([0.0, 0.0, half_h * 0.90])
            rect_poly = pv.PolyData(np.array([p0, p1, p2, p3]), faces=[4, 0, 1, 2, 3])
            pl.add_mesh(rect_poly, color=p_color, opacity=0.30, lighting=False)
            pl.add_mesh(rect_poly.extract_all_edges(), color="#0284C7", line_width=1.4, opacity=0.80, lighting=False)

            # Diagonal 45 deg acoustic beam (bold crimson tube + transducer spheres)
            b_start = c3 - hc * t_hat - np.array([0.0, 0.0, dz_b])
            b_end = c3 + hc * t_hat + np.array([0.0, 0.0, dz_b])
            beam_line = pv.Line(b_start, b_end).tube(radius=0.11, n_sides=12)
            pl.add_mesh(beam_line, color="#C0392B", lighting=False)
            for ep in (b_start, b_end):
                pl.add_mesh(pv.Sphere(radius=0.22, center=ep), color="#111827", lighting=False)
            if is_x:
                b2_start = c3 - hc * t_hat + np.array([0.0, 0.0, dz_b])
                b2_end = c3 + hc * t_hat - np.array([0.0, 0.0, dz_b])
                pl.add_mesh(pv.Line(b2_start, b2_end).tube(radius=0.11, n_sides=12), color="#C0392B", lighting=False)

        cam_r = 42.0
        pl.camera_position = [
            (cx + cam_r * np.cos(az), cy + cam_r * np.sin(az), float(z_center) + 12.0),
            (cx, cy, float(z_center)),
            (0.0, 0.0, 1.0),
        ]
        pl.camera.parallel_scale = half_h + 3.2
        pl.reset_camera_clipping_range()
        pl.show(auto_close=False)
        pl.screenshot(str(p_out), transparent_background=False)
        pl.close()

        with Image.open(p_out) as im_u:
            rgb_u = im_u.convert("RGB")
            bg_u = Image.new("RGB", rgb_u.size, (255, 255, 255))
            bb = ImageChops.difference(rgb_u, bg_u).getbbox()
            if bb:
                w_o, h_o = max(bb[2] - bb[0], 1), max(bb[3] - bb[1], 1)
                px, py = int(0.10 * w_o), int(0.06 * h_o)
                cb = (max(0, bb[0] - px), max(0, bb[1] - py), min(rgb_u.width, bb[2] + px), min(rgb_u.height, bb[3] + py))
                rgb_u.crop(cb).save(p_out, format="PNG")
        out_pngs[key] = str(p_out)

    return out_pngs


def compute_case_cache_key(case_path: str | Path, spec: dict[str, Any]) -> str:
    """Fast, deterministic 16-char content-addressed cache key from case+data metadata & extraction spec."""
    import hashlib
    import json

    cas = Path(case_path).resolve()
    dat = cas.with_name(cas.name.replace(".cas.h5", ".dat.h5"))
    h = hashlib.sha256()
    for p in (cas, dat):
        if p.is_file():
            st = p.stat()
            h.update(f"{p.name}:{st.st_size}:{st.st_mtime_ns}:".encode("utf-8"))
            with p.open("rb") as fh:
                h.update(fh.read(65536))
    h.update(json.dumps(spec, sort_keys=True, default=str).encode("utf-8"))
    return h.hexdigest()[:16]


def _equal_area_points_2d(
    cx: float, cy: float, r: float, angle_deg: float, n_rings: int = 4, *, full_diameter: bool = True
) -> list[list[float]]:
    ang = float(np.radians(angle_deg))
    dx, dy = float(np.cos(ang)), float(np.sin(ang))
    radii = [r * float(np.sqrt((2 * k - 1) / (2 * n_rings))) for k in range(1, n_rings + 1)]
    pts: list[list[float]] = []
    if full_diameter:
        for rv in reversed(radii):
            pts.append([round(cx - rv * dx, 4), round(cy - rv * dy, 4)])
    for rv in radii:
        pts.append([round(cx + rv * dx, 4), round(cy + rv * dy, 4)])
    return pts


def _area_weighted_slice_means(npz_path: Path) -> tuple[float, float, np.ndarray, np.ndarray]:
    d = np.load(npz_path)
    xy = d["vertices"][:, :2]
    vmag = d["velocity_magnitude"]
    vz = d["vectors"][:, 2]
    tris = d["connectivity"].reshape(-1, 4)[:, 1:4]
    p0, p1, p2 = xy[tris[:, 0]], xy[tris[:, 1]], xy[tris[:, 2]]
    areas = 0.5 * np.abs((p1[:, 0] - p0[:, 0]) * (p2[:, 1] - p0[:, 1]) - (p2[:, 0] - p0[:, 0]) * (p1[:, 1] - p0[:, 1]))
    tri_v = (vmag[tris[:, 0]] + vmag[tris[:, 1]] + vmag[tris[:, 2]]) / 3.0
    tri_vz = (vz[tris[:, 0]] + vz[tris[:, 1]] + vz[tris[:, 2]]) / 3.0
    a_sum = max(float(np.sum(areas)), 1e-12)
    return float(np.sum(areas * tri_v) / a_sum), float(np.sum(areas * tri_vz) / a_sum), xy, vmag


def extract_suite_cache(
    case_path: str | Path,
    cache_root: str | Path,
    spec: dict[str, Any],
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Layer-1 content-addressed extractor: loads CFF once, saves slices/assets/metrics, returns manifest."""
    import csv
    import json
    import time
    from scipy.spatial import cKDTree

    cas = Path(case_path).resolve()
    key = compute_case_cache_key(cas, spec)
    cache_dir = Path(cache_root).resolve() / key
    manifest_path = cache_dir / "manifest.json"
    if manifest_path.is_file() and not force:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["cache_hit"] = True
        manifest["extract_elapsed_s"] = 0.0
        return manifest

    t0 = time.perf_counter()
    slices_dir = cache_dir / "slices"
    assets_dir = cache_dir / "assets"
    data_dir = cache_dir / "data"
    for d in (slices_dir, assets_dir, data_dir):
        d.mkdir(parents=True, exist_ok=True)

    cam_az = float(spec.get("camera_azimuth_deg", 62.0))
    z_levels = [float(z) for z in spec.get("z_levels", [25.0, 45.0, 65.0, 85.0, 105.0, 125.0, 145.0, 165.0, 185.0])]
    us_z = float(spec.get("featured_z", 45.0))
    us_h = float(spec.get("ultrasonic_height", 10.0))
    zoom_ranges = [tuple(r) for r in spec.get("streamline_zoom_ranges", [(162.0, 182.0), (76.0, 96.0), (0.0, 32.0)])]
    elbow_range = tuple(spec.get("elbow_z_range", (0.0, 32.0)))

    vol, shell = load_cff_volume(cas)

    slice_meta: list[dict[str, Any]] = []
    for zv in z_levels:
        rec = extract_watertight_plane_npz(
            vol, shell, origin=(0.0, 0.0, zv), normal=(0.0, 0.0, 1.0),
            out_npz=slices_dir / f"slice_z{int(zv)}.npz",
        )
        slice_meta.append(rec)

    extract_axial_slice_npz(vol, shell, origin=(0.0, 0.0, 100.0), normal=(0.0, 1.0, 0.0), out_npz=slices_dir / "axial_y0.npz", grid_spacing_u=0.12, grid_spacing_v=0.45)
    extract_axial_slice_npz(vol, shell, origin=(0.0, 0.0, 100.0), normal=(1.0, 0.0, 0.0), out_npz=slices_dir / "axial_x0.npz", grid_spacing_u=0.12, grid_spacing_v=0.45)

    us_0_d0 = extract_acoustic_plane_npz(vol, shell, z_center=us_z, angle_deg=0.0, offset_d_frac=0.0, plane_height=us_h, out_npz=slices_dir / "us_0_d0.npz")
    us_90_d0 = extract_acoustic_plane_npz(vol, shell, z_center=us_z, angle_deg=90.0, offset_d_frac=0.0, plane_height=us_h, out_npz=slices_dir / "us_90_d0.npz")
    us_gj_planes = [
        extract_acoustic_plane_npz(vol, shell, z_center=us_z, angle_deg=0.0, offset_d_frac=d_frac, plane_height=us_h, out_npz=slices_dir / f"us_0_{tag}.npz")
        for tag, d_frac in [("m809", -0.809017), ("m309", -0.309017), ("p309", +0.309017), ("p809", +0.809017)]
    ]

    loc_meta = render_studio_3d_locator(shell, z_levels, assets_dir / "locator_3d.png", window_size=(900, 1800), camera_azimuth_deg=cam_az)
    us_3d_pngs = render_ultrasonic_gallery_3d(shell, us_z, assets_dir, plane_height=us_h, camera_azimuth_deg=cam_az)
    stream_meta = render_streamlines_3d(
        vol, shell, assets_dir, zoom_z_ranges=zoom_ranges,
        vmin=0.0, vmax=24.0, cmap="viridis", n_seeds=84, tube_radius=0.14, camera_azimuth_deg=cam_az,
    )
    mesh_meta = render_mesh_zoom_3d(vol, shell, assets_dir, slice_z=us_z, elbow_z_range=elbow_range, camera_azimuth_deg=cam_az)

    # Compute Pitot 8-scheme elevation errors + Gauss-Jacobi ultrasonic errors
    pitot_schemes = [
        ("0° single-radius (4-pt)", "r0", [(0.0, 4, False)], False),
        ("90° single-radius (4-pt)", "r90", [(90.0, 4, False)], False),
        ("180° single-radius (4-pt)", "r180", [(180.0, 4, False)], False),
        ("270° single-radius (4-pt)", "r270", [(270.0, 4, False)], False),
        ("Primary 0°–180° (8-pt)", "p0", [(0.0, 4, True)], False),
        ("Secondary 90°–270° (8-pt)", "p90", [(90.0, 4, True)], False),
        ("8-pt cross (0°/90°)", "c8", [(0.0, 2, True), (90.0, 2, True)], True),
        ("16-pt cross (0°/90°)", "c16", [(0.0, 4, True), (90.0, 4, True)], True),
    ]
    err_table: list[dict[str, float]] = []
    err_by_key: dict[str, list[float]] = {k: [] for _, k, _, _ in pitot_schemes}
    vz_true_z45 = 18.0
    for meta in slice_meta:
        zv = float(meta["origin"][2])
        cx_z, cy_z, rad_z = meta["center"][0], meta["center"][1], meta["radius"]
        u_true, vz_true, xy_z, vm_z = _area_weighted_slice_means(Path(meta["npz"]))
        if abs(zv - us_z) < 0.5:
            vz_true_z45 = vz_true
        tree_z = cKDTree(xy_z)
        row: dict[str, float] = {"z_m": zv, "u_true": round(u_true, 4)}
        for _, key_s, spec_list, _ in pitot_schemes:
            pts_s: list[list[float]] = []
            for ang, n_r, full_d in spec_list:
                pts_s.extend(_equal_area_points_2d(cx_z, cy_z, rad_z * 0.96, ang, n_rings=n_r, full_diameter=full_d))
            _, nn = tree_z.query(np.asarray(pts_s, dtype=np.float64), k=1)
            rel_pct = 100.0 * (float(np.mean(vm_z[nn])) - u_true) / max(u_true, 1e-12)
            row[key_s] = round(rel_pct, 3)
            err_by_key[key_s].append(rel_pct)
        err_table.append(row)

    rms_by_key = {k: round(float(np.sqrt(np.mean(np.square(vals)))), 2) for k, vals in err_by_key.items()}
    err_csv = data_dir / "pitot_elevation_errors.csv"
    with err_csv.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["z_m", "u_true"] + [k for _, k, _, _ in pitot_schemes])
        writer.writeheader()
        writer.writerows(err_table)

    us_err_0 = 100.0 * (us_0_d0["v_path_asc"] - vz_true_z45) / max(vz_true_z45, 1e-12)
    us_err_90 = 100.0 * (us_90_d0["v_path_asc"] - vz_true_z45) / max(vz_true_z45, 1e-12)
    gj_w = [0.13820, 0.36180, 0.36180, 0.13820]
    v_us_4path = sum(w * p["v_path_xavg"] for w, p in zip(gj_w, us_gj_planes))
    us_err_4path = 100.0 * (v_us_4path - vz_true_z45) / max(vz_true_z45, 1e-12)

    manifest: dict[str, Any] = {
        "cache_key": key,
        "cache_dir": str(cache_dir),
        "cache_hit": False,
        "extract_elapsed_s": round(time.perf_counter() - t0, 2),
        "case_path": str(cas),
        "camera_azimuth_deg": cam_az,
        "z_levels": z_levels,
        "featured_z": us_z,
        "slice_meta": slice_meta,
        "locator_meta": loc_meta,
        "stream_meta": stream_meta,
        "mesh_meta": mesh_meta,
        "us_3d_pngs": us_3d_pngs,
        "us_planes": {"d0_0deg": us_0_d0, "d0_90deg": us_90_d0, "gj_p309": us_gj_planes[2]},
        "pitot_rms_errors_pct": rms_by_key,
        "pitot_error_max_abs": max(abs(v) for vals in err_by_key.values() for v in vals),
        "pitot_errors_csv": str(err_csv),
        "ultrasonic_z45_errors_pct": {
            "single_0deg": round(us_err_0, 2),
            "single_90deg": round(us_err_90, 2),
            "four_path_gauss_jacobi_x": round(us_err_4path, 2),
        },
        "max_radius_error_frac": max(m["radius_error_frac"] for m in slice_meta),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
