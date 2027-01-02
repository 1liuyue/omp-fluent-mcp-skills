"""Execute a frozen plan into a new portable, independently auditable directory."""
from __future__ import annotations

from functools import cache
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from ..security import build_minimal_env, resolve_confined_path
from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT
from .audit import (audit_figure_manifest, check_colorbar_ticks, check_image_content,
                    check_shared_colorbar_consistency, check_text_bbox_collisions, effective_dpi)
from .mpl_helpers import collect_text_bboxes
from .renderer import _FIGURE_ID_RE
from .planes import project, triangles
from .vizspec import CHARTS, RenderPlan


def _profile_x(data):
    if not data.points_m:
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    points = np.array(data.points_m)
    if points.shape[1] == 1:
        return points[:, 0]
    return np.r_[0., np.linalg.norm(np.diff(points, axis=0), axis=1).cumsum()]


def _chart(ax, panel, fields, overlays, font):
    from matplotlib.ticker import MaxNLocator

    kind = panel.renderer_id
    for ref, data in zip(panel.sources, fields):
        values = data.values
        if kind == "histogram":
            ax.hist(values, bins=panel.style.bins, color="#23637c")
            ax.set(xlabel=data.unit, ylabel="Count")
        elif kind == "bar_comparison":
            if panel.panel_id == "five_bands" and len(values) != 5:
                raise ValueError("VIZ_MACRO_ARGS")
            if panel.style.categories:
                if len(panel.style.categories) != len(values):
                    raise ValueError("VIZ_SUPPORT_MISMATCH")
                ax.barh(np.arange(len(values)), values, color="#23637c")
                ax.set_yticks(np.arange(len(values)), panel.style.categories)
                ax.set_xlabel(data.unit)
            else:
                ax.bar(np.arange(1, len(values)+1), values, color="#23637c")
                ax.set_ylabel(data.unit)
        else:
            label = getattr(ref, "observation_id", "Difference")
            x = _profile_x(data)
            for i, (start, end) in enumerate(zip((0, *data.breaks), (*data.breaks, len(values)))):
                index = list(panel.sources).index(ref)
                ax.plot(x[start:end], values[start:end], lw=1.2, label=label if not i else None,
                        color=f"C{index%10}", linestyle=("-", "--", "-.", ":")[index%4],
                        marker="o" if end-start == 1 else None)
            ax.set(xlabel=panel.style.x_label or data.x_unit, ylabel=panel.style.y_label or data.unit)
            if kind == "convergence_curve" and all(min(f.values) > 0 for f in fields) and not overlays:
                ax.set_yscale("log")
                ax.yaxis.set_major_formatter(lambda value, pos: f"{value:.3g}")
                ax.yaxis.set_minor_formatter("")
    for o in overlays:
        x, y = np.array(o.x_values), np.array(o.y_values)
        if o.style == "errorbar":
            ax.errorbar(x, y, yerr=o.y_err, fmt="o", ms=3, capsize=2, label=o.label)
        elif o.style == "band":
            ax.fill_between(x, y-o.y_err, y+o.y_err, alpha=.25, label=o.label)
        else:
            ax.plot(x, y, "-" if o.style == "line" else "o", label=o.label)
    if overlays or len(fields) > 1:
        ax.legend(loc="lower center", bbox_to_anchor=(.5, 1.), ncol=len(fields)+len(overlays),
                  fontsize=font, frameon=False, handlelength=1, columnspacing=1)
    for axis in (ax.xaxis, ax.yaxis):
        if axis.get_scale() == "linear" and not (panel.style.categories and axis is ax.yaxis):
            axis.set_major_locator(MaxNLocator(4))
        axis.label.set_size(font)
        axis.get_offset_text().set_size(font)
    ax.tick_params(labelsize=font)
    ax.tick_params(axis="x", pad=font)


def _spatial(ax, panel, data, mapper, spatial3d, reconstruction=None):
    from mpl_toolkits.mplot3d.art3d import Line3DCollection, Poly3DCollection

    q, values = np.array(data.points_m), np.array(data.values)
    kind = panel.renderer_id
    if q.ndim != 2 or q.shape[1] < (3 if spatial3d else 2):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    ax.set_axis_off()
    if spatial3d:
        if kind == "streamtube_3d":
            import pyvista as pv

            if not data.paths:
                raise ValueError("VIZ_PATHS_REQUIRED")
            paths = pv.PolyData(q, lines=[k for path in data.paths for k in (len(path), *path)])
            paths.point_data["scalar"] = values
            tube = paths.tube(radius=panel.style.tube_radius_m, n_sides=10, capping=True).triangulate()
            if not tube.n_cells:
                raise ValueError("VIZ_EMPTY_TUBES")
            q = np.asarray(tube.points)
            faces = tube.regular_faces
            colors = mapper.to_rgba(tube.point_data["scalar"][faces].mean(axis=1))
            ax.add_collection3d(Poly3DCollection(q[faces], facecolors=colors, edgecolors=colors,
                                                 linewidths=.1, rasterized=True))
        elif kind == "streamline_3d":
            if not data.paths:
                raise ValueError("VIZ_PATHS_REQUIRED")
            edges = np.array([(a, b) for path in data.paths for a, b in zip(path, path[1:])])
            ax.add_collection3d(Line3DCollection(q[edges], colors=mapper.to_rgba(values[edges].mean(1)),
                                                 linewidths=1.6))
        elif data.faces:
            colors = mapper.to_rgba(values if data.association == "cell" else
                                    [values[list(f)].mean() for f in data.faces])
            ax.add_collection3d(Poly3DCollection([q[list(f)] for f in data.faces], facecolors=colors,
                                                 edgecolors=colors, linewidths=.2, rasterized=True))
        else:
            ax.scatter(*q.T, c=mapper.to_rgba(values), depthshade=False, s=6)
        if panel.style.outline:
            ax.add_collection3d(Line3DCollection(panel.style.outline, colors="#344e5f", linewidths=.6))
            q = np.vstack((q, np.asarray(panel.style.outline).reshape(-1, 3)))
        ax.auto_scale_xyz(*q.T)
        spread = np.ptp(q, axis=0)
        ax.set_box_aspect(np.maximum(spread, spread.max()*.01), zoom=1.05)
        ax.set_proj_type("ortho")
        ax.view_init(*panel.style.camera)
        return
    q, vectors = project(q, data.vectors, data.normal)
    x, y = q[:, 0], q[:, 1]
    ax.set_aspect("equal", adjustable="box")
    if kind == "vector_quiver":
        u, v = vectors.T
        step = panel.style.stride
        scale = panel.style.arrow_scale
        if scale is None:
            scale = float(np.hypot(u, v).max()) * max(6., np.sqrt(len(x[::step]))*1.35)
        if not scale:
            raise ValueError("VIZ_NO_IN_PLANE_VELOCITY")
        ax.margins(.2)
        ax.quiver(x[::step], y[::step], u[::step], v[::step], values[::step], pivot="middle",
                  cmap=mapper.cmap, norm=mapper.norm, angles="xy", scale=scale,
                  width=min(.012, .6/max(1, np.sqrt(len(x[::step])))))
    elif data.faces:
        if data.association == "cell":
            from matplotlib.collections import LineCollection, PolyCollection
            polys = [q[list(c)] for c in data.faces]
            if reconstruction is not None:
                reconstruction.draw(ax, mapper.cmap.name, *mapper.get_clim(),
                                    window=panel.style.window_m if not reconstruction.sigma else None)
            elif all(len(c) == 2 for c in data.faces):
                ax.add_collection(LineCollection(polys, array=values, norm=mapper.norm,
                                                 cmap=mapper.cmap, linewidths=2.4))
            else:
                ax.add_collection(PolyCollection(polys, array=values, norm=mapper.norm,
                                                 cmap=mapper.cmap, antialiased=False, rasterized=True))
            ax.autoscale_view()
        else:
            ax.tripcolor(x, y, triangles(q, data.faces), values, cmap=mapper.cmap, norm=mapper.norm, shading="gouraud")
        if kind == "mesh_slice":
            from matplotlib.collections import LineCollection
            ax.add_collection(LineCollection([q[list(c)+[c[0]], :2] for c in data.faces],
                                             linewidths=.55, colors="#182436"))
    elif kind == "mesh_slice":
        raise ValueError("VIZ_FACES_REQUIRED")
    else:
        ax.scatter(x, y, c=mapper.to_rgba(values), s=12)
    if panel.style.window_m:
        a, b, c, d = panel.style.window_m
        ax.set(xlim=(a, b), ylim=(c, d))
    if panel.style.zoom:
        i = values.argmax() if panel.style.zoom == "maximum" else values.argmin()
        span = max(np.ptp(x), np.ptp(y))*.12
        center = q[list(data.faces[i])].mean(0) if data.association == "cell" else q[i]
        ax.set(xlim=(center[0]-span, center[0]+span), ylim=(center[1]-span, center[1]+span))


@cache
def pyvista_offscreen_available() -> bool:
    """Exercise the native OpenGL driver outside the caller's process."""
    probe = """
import pyvista as pv
plotter = pv.Plotter(off_screen=True, window_size=(16, 16))
try:
    plotter.add_mesh(pv.Plane(), lighting=False)
    pixels = plotter.screenshot()
    if pixels is None or pixels.shape[:2] != (16, 16):
        raise RuntimeError("Invalid screenshot")
finally:
    plotter.close()
"""
    display = {key: os.environ[key] for key in ("DISPLAY", "XAUTHORITY") if key in os.environ}
    try:
        result = subprocess.run([sys.executable, "-I", "-c", probe], env=build_minimal_env(extra=display),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _surface_image(ax, data, mapper, panel, backend, size, dpi):
    """Render point or cell colors from the frozen S7 scale. The layout owns all annotations."""
    if backend == "pyvista" and not pyvista_offscreen_available():
        raise ValueError("PYVISTA_OPENGL_UNAVAILABLE")
    import pyvista as pv

    q = np.asarray(data.points_m, dtype=float)
    planar = panel.renderer_id == "contour_2d"
    if q.ndim != 2 or q.shape[1] < (2 if planar else 3):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if planar:
        q, _ = project(q, normal=data.normal)
        q = np.column_stack([q[:, :2], np.zeros(len(q))])
    frame = None
    if planar:
        lo, hi = q[:, :2].min(0), q[:, :2].max(0)
        if panel.style.window_m:
            a, b, c, d = panel.style.window_m
            lo, hi = np.array([a, c]), np.array([b, d])
        elif panel.style.zoom:
            i = np.argmax(data.values) if panel.style.zoom == "maximum" else np.argmin(data.values)
            center = q[list(data.faces[i]), :2].mean(0) if data.association == "cell" else q[i, :2]
            radius = .12 * max(hi - lo)
            lo, hi = center - radius, center + radius
        span = hi - lo
        scale = max(span[1], span[0] * size[1] / size[0]) / 2
        if not scale:
            raise ValueError("VIZ_INVALID_WINDOW")
        frame = (*((lo + hi) / 2), scale * 1.01)
    state = {}
    faces = [v for face in data.faces for v in (len(face), *face)]
    surface = pv.PolyData(q, faces=faces) if faces else pv.PolyData(q)
    association = "CELLS" if data.association == "cell" else "POINTS"
    arrays = surface.cell_data if association == "CELLS" else surface.point_data
    arrays["color"] = mapper.to_rgba(data.values, bytes=True)[:, :3]
    if backend == "paraview":
        from .paraview_exec import PVBatch, execute_pvbatch
        with TemporaryDirectory() as directory:
            root = Path(directory)
            surface.save(root/"surface.vtp")
            batch = PVBatch(input_path="surface.vtp", output_png="panel.png", field_name="color",
                            camera=None if planar else panel.style.camera, frame=frame,
                            width_pt=size[0], height_pt=size[1], dpi=dpi, direct_rgb=True, association=association)
            receipt = execute_pvbatch(batch, root)
            if receipt.state != "rendered":
                raise ValueError(receipt.reason or "PV_RENDER_FAILED")
            state = receipt.camera_state or {}
            with Image.open(root/"panel.png") as image:
                pixels = np.array(image)
    else:
        plotter = pv.Plotter(off_screen=True, window_size=[math.ceil(v*dpi/72) for v in size])
        try:
            plotter.set_background("white")
            plotter.add_mesh(surface, scalars="color", preference=data.association, rgb=True,
                             lighting=False, show_scalar_bar=False)
            plotter.enable_parallel_projection()
            if planar:
                plotter.view_xy()
            else:
                elev, azim = np.deg2rad(panel.style.camera)
                plotter.view_vector([np.cos(azim)*np.cos(elev), np.sin(azim)*np.cos(elev), np.sin(elev)],
                                    viewup=[-np.cos(azim)*np.sin(elev), -np.sin(azim)*np.sin(elev), np.cos(elev)])
            plotter.reset_camera()
            if frame:
                x, y, radius = frame
                plotter.camera_position = [(x, y, 5*radius), (x, y, 0.), (0., 1., 0.)]
                plotter.camera.parallel_scale = radius
                plotter.reset_camera_clipping_range()
                state = dict(center=plotter.camera.focal_point, parallel_scale=plotter.camera.parallel_scale,
                             position=plotter.camera.position, up=plotter.camera.up)
            pixels = plotter.screenshot()
        finally:
            plotter.close()
    ax.set_axis_off()
    if frame:
        x, y, radius = frame
        dx = radius * pixels.shape[1] / pixels.shape[0]
        ax.imshow(pixels, extent=(x-dx, x+dx, y-radius, y+radius))
    else:
        ax.imshow(pixels)
    check = {}
    if frame:
        # Pixel-centre mapping for orthographic surface renders. Use the backend camera readback.
        radius = float(state["parallel_scale"])
        aspect = pixels.shape[1]/pixels.shape[0]
        origin = np.asarray(state["center"][:2])
        corners = np.vstack((lo, hi, (lo+hi)/2))
        projected = ((corners-origin)/[radius*aspect, radius]+1)*.5
        target = ((corners-frame[:2])/[frame[2]*aspect, frame[2]]+1)*.5
        delta = float(np.max(np.abs((projected-target)*pixels.shape[1::-1])))
        if not np.isfinite(delta) or delta > 1:
            raise ValueError("VIZ_PROJECTION_DRIFT")
        check = dict(control_points_m=corners.tolist(), projection_error_px=delta)
    return dict(frame=frame, actual=state, resolution=list(pixels.shape[:2][::-1]), **check)


def _draw(plan, png, backend=None, *, reconstructions=None, style=None, vector_limits=None, raw_view=False):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import LogNorm, Normalize
    from matplotlib.figure import Figure

    layout = plan.spec.layout
    width, height, dpi = layout.width_pt, layout.height_pt, layout.dpi
    pixels = [math.ceil(v*dpi/72) for v in (width, height)]
    if math.prod(pixels) > 64_000_000 or max(pixels) > 32768:
        raise ValueError("VIZ_INVALID_RESOLUTION")
    fig = Figure(figsize=[(v+.01)/dpi for v in pixels], dpi=dpi, facecolor="white")
    FigureCanvasAgg(fig)
    from .diagnostics import draw_profile, profile
    from .layers import spatial_layers
    axes, bars, views, profiles, layers = [], {}, {}, {}, {}
    scales = {s.group_id: s for s in plan.scales}
    comparable_profiles = {}
    from .layers import vector_maxima
    maxima = vector_limits or vector_maxima(plan)

    def rect(x, y, w, h):
        return [x/width, y/height, w/width, h/height]

    for panel, box in zip(plan.spec.panels, plan.boxes):
        fields = [f.data for f in plan.fields if f.panel_id == panel.panel_id]
        overlays = [o for o in plan.spec.reference_overlays if o.panel_id == panel.panel_id]
        x, y, w, h = box.rect_pt
        font = box.font_pt
        spatial3d = panel.renderer_id.endswith("_3d")
        surface = backend and panel.renderer_id in ("contour_2d", "slice_3d", "iso_surface_3d", "locator_3d")
        ax = fig.add_axes(rect(x, y, w, h), projection="3d" if spatial3d and not surface else None)
        axes.append(ax)
        letter = (style or {}).get("panel_letters", {}).get(panel.panel_id)
        if letter:
            fig.text((x+2)/width, (y+h+font*1.1)/height, letter, va="center",
                     fontsize=8, fontweight="bold", fontstyle="normal", gid="panel-"+letter)
        title = panel.title
        if raw_view and panel.style.raw_title:
            prefix = f"({chr(96+len(axes))}) " if len(plan.spec.panels) > 1 and not letter else ""
            title = prefix + panel.style.raw_title
        if title:
            offset = 3.8 if overlays or len(fields) > 1 or panel.renderer_id == "cell_profile" else 1.1
            fig.text((x+w/2)/width, (y+h+font*offset)/height, title, ha="center",
                     va="center", fontsize=font, parse_math=False)
        if panel.renderer_id == "cell_profile":
            rows = profile(fields[0], panel.style.profile_m, (reconstructions or {}).get(panel.panel_id))
            profiles[panel.panel_id] = rows
            from .labels import quantity_name
            ref = panel.sources[0]
            draw_profile(ax, rows, fields[0].unit, font, line=panel.style.profile_m,
                         quantity=panel.style.y_label or quantity_name(ref),
                         regions=[region for region, _ in fields[0].regions])
            signature = (panel.style.profile_m, fields[0].unit, fields[0].normal, ref.kind,
                         getattr(ref, "field_id", None), getattr(ref, "component", None))
            comparable_profiles.setdefault(signature, []).append((panel.panel_id, ax))
            continue
        if panel.renderer_id in CHARTS:
            _chart(ax, panel, fields, overlays, font)
            continue
        scale = scales[box.group]
        log = scale.scale == "log"
        norm = (LogNorm if log else Normalize)(*scale.bounds)
        mapper = ScalarMappable(norm=norm, cmap=scale.colormap)
        if panel.renderer_id == "scene_3d":
            if backend:
                raise ValueError("VIZ_NATIVE_SCENE_UNSUPPORTED")
            bounds, drawn = [], []
            for spec, data in zip(panel.style.layers_3d, fields, strict=True):
                start = len(ax.collections)
                _spatial(ax, panel.model_copy(update={"renderer_id": spec.renderer_id}), data, mapper, True)
                for collection in ax.collections[start:]:
                    collection.set_alpha(spec.opacity)
                bounds.append(np.asarray(data.points_m))
                drawn.append(dict(renderer=spec.renderer_id, opacity=spec.opacity, backend="matplotlib"))
            coordinates = np.vstack(bounds)
            spread = np.ptp(coordinates, axis=0)
            ax.auto_scale_xyz(*coordinates.T, had_data=False)
            ax.set_box_aspect(np.maximum(spread, spread.max()*.01), zoom=1.05)
            views[panel.panel_id] = dict(layers=drawn, projection="ortho", camera=panel.style.camera,
                                         bounds=[coordinates.min(0).tolist(), coordinates.max(0).tolist()])
        elif surface:
            views[panel.panel_id] = _surface_image(ax, fields[0], mapper, panel, backend, (w, h), dpi)
        else:
            _spatial(ax, panel, fields[0], mapper, spatial3d, (reconstructions or {}).get(panel.panel_id))
        if panel.renderer_id == "contour_2d":
            layer = layers[panel.panel_id] = spatial_layers(ax, fields[0], panel, font,
                                                           maximum=maxima.get(box.group))
            if panel.style.isolines and not raw_view:
                from .layers import draw_isolines
                layer["isolines"] = draw_isolines(ax, panel.style.isolines,
                                                   (reconstructions or {}).get(panel.panel_id), font)
            if not surface and ax.images:
                from .diagnostics import raster_statistics
                layer["display_grid"] = raster_statistics(
                    ax.images[0], ax.get_xlim(), ax.get_ylim(),
                    png.with_suffix(f".grid-{len(axes)-1}.bin") if style else None)
        if box.draw_bar:
            cax = fig.add_axes(rect(x+w+font, y+font, font, h-2*font))
            cb = fig.colorbar(mapper, cax=cax)
            cb.outline.set_linewidth(.65)
            ticks = (np.geomspace if log else np.linspace)(*scale.bounds, 5 if h >= 18*font and not log else 3)
            labels = [f"{v:.4g}" for v in ticks]
            if log and len(set(labels)) < len(ticks):
                labels = [f"{v:.10g}" for v in ticks]
            if not log:
                precision = max(0, 9-math.floor(math.log10(ticks[-1]-ticks[0])))
                labels = [f"{v:.{precision}f}" for v in ticks]
                while all("." in s and s.endswith("0") for s in labels):
                    labels = [s[:-1] for s in labels]
                labels = [s.rstrip(".") for s in labels]
            cb.set_ticks(ticks, labels=labels)
            cb.ax.minorticks_off()
            cb.ax.tick_params(labelsize=font)
            from .labels import display_unit
            cb.ax.set_title(display_unit(scale.unit), fontsize=font, pad=font)
            bars[box.group] = cb
    for group in comparable_profiles.values():
        for dimension in ("x", "y"):
            limits = [getattr(ax, f"get_{dimension}lim")() for _, ax in group]
            extent = [float(min(v[0] for v in limits)), float(max(v[1] for v in limits))]
            for pid, ax in group:
                getattr(ax, f"set_{dimension}lim")(extent)
                layers.setdefault(pid, {})[dimension + "lim"] = extent
    # Choose the open side of a peak after matching the comparison axes.
    for group in comparable_profiles.values():
        for pid, ax in group:
            for label in ax.texts:
                if label.get_gid() == "profile-extreme":
                    from .diagnostics import place_peak_label
                    place_peak_label(ax, label, profiles[pid], fig.canvas.get_renderer())
    boxes, size = collect_text_bboxes(fig)
    text = check_text_bbox_collisions(boxes, canvas_size=size)
    if text["verdict"] != MECHANICAL_MAX_VERDICT:
        raise ValueError(f"VIZ_TEXT_COLLISION {text}")
    ticks = {name: [cb.get_ticks().tolist(), [t.get_text() for t in cb.ax.get_yticklabels()]]
             for name, cb in bars.items()}
    rois = []
    for ax in axes:
        x0, y0, x1, y1 = map(round, ax.bbox.extents)
        pad = math.ceil(dpi/72)
        rois.append([pixels[1]-y1+pad, x0+pad, pixels[1]-y0-pad, x1-pad])
    Image.fromarray(np.asarray(fig.canvas.buffer_rgba())).save(png, dpi=(dpi, dpi))
    measurements = dict(boxes=boxes, ticks=ticks, rois=rois, views=views, profiles=profiles, layers=layers, backend=backend or "matplotlib")
    if style and not raw_view:
        from .print_bundle import export_print
        fig.set_size_inches(width/72, height/72)
        measurements["print_qc"] = export_print(fig, png, style)
    fig.clear()
    return measurements


def figure_audit(plan: RenderPlan, manifest_path, manifest_sha256):
    """Recheck pixels, text, scales and manifest against the retained receipt."""
    plan.verify()
    manifest = Path(manifest_path)
    root = manifest.parent
    if sha256_file(manifest) != manifest_sha256:
        raise ValueError("VIZ_MANIFEST_DRIFT")
    doc = json.loads(manifest.read_bytes())
    integrity = audit_figure_manifest(manifest)
    if integrity["verdict"] != MECHANICAL_MAX_VERDICT or doc["plan_sha256"] != plan.plan_sha256:
        raise ValueError(f"VIZ_MANIFEST_DRIFT {integrity}")
    path = resolve_confined_path(doc["figures"][0]["image_rel_path"], [root], must_exist=True)
    if doc["figures"][0].get("measurement_version")==2:
        if integrity["semantic_verified"] != [doc["figures"][0]["figure_id"]]:
            raise ValueError("VIZ_PRODUCT_UNVERIFIED")
        return dict(verdict=integrity["verdict"],manifest=integrity)
    if doc.get("sheets"):
        from .composition import sheets
        pages = sheets(plan, doc["rows_per_sheet"])
        audits = []
        for page, record in zip(pages, doc["sheets"], strict=True):
            if page.plan_sha256 != record["plan_sha256"]:
                raise ValueError("VIZ_PAGE_DRIFT")
            img = resolve_confined_path(root/record["image"], [root], must_exist=True)
            audits.append(_audit_pixels(page, img, record))
        qc = dict(audits[0], sheets=audits)
    else:
        qc = _audit_pixels(plan, path, doc)
    return dict(qc, manifest=integrity)


def _audit_pixels(plan, path, doc):
    layout = plan.spec.layout
    with Image.open(path) as image:
        dpi = effective_dpi(image.size, layout.width_pt, layout.height_pt)
        if dpi < layout.dpi:
            raise ValueError("VIZ_INVALID_RESOLUTION")
        array = np.asarray(image.convert("RGBA"))
        text = check_text_bbox_collisions(doc["boxes"], canvas_size=image.size)
    if text["verdict"] != MECHANICAL_MAX_VERDICT:
        raise ValueError("VIZ_TEXT_COLLISION")
    if len(doc["rois"]) != len(plan.boxes):
        raise ValueError("VIZ_LAYOUT_INVALID")
    content = []
    for box, roi in zip(plan.boxes, doc["rois"]):
        uniform = box.group and all(f.true_range[0] == f.true_range[1]
                                    for f in plan.fields if f.panel_id == box.panel_id)
        panel = next(p for p in plan.spec.panels if p.panel_id == box.panel_id)
        if panel.style.window_m and not uniform:
            data = next(f.data for f in plan.fields if f.panel_id == box.panel_id)
            if data.association == "cell":
                xy, _ = project(data.points_m, normal=data.normal)
                a, b, c, d = panel.style.window_m
                visible = [value for face, value in zip(data.faces, data.values)
                           if (xy[list(face)].max(0) > (a, c)).all() and (xy[list(face)].min(0) < (b, d)).all()]
                uniform = bool(visible) and min(visible) == max(visible)
        qc = check_image_content(array, roi_box=roi, uniform_field_expected=bool(uniform))
        if (qc["verdict"] != MECHANICAL_MAX_VERDICT or qc["all_white"] or qc["all_black"]
                or (qc["non_background_ratio"] < .005 and not qc["uniform_image"])):
            raise ValueError(f"VIZ_BLANK_PANEL {box.panel_id}")
        content.append(qc)
    colors = []
    for scale in plan.scales:
        ids = {b.panel_id for b in plan.boxes if b.group == scale.group_id}
        ranges = [f.true_range for f in plan.fields if f.panel_id in ids]
        coverage = check_shared_colorbar_consistency(ranges, scale.bounds, tol=0)
        ticks = check_colorbar_ticks(*doc["ticks"][scale.group_id], true_range=scale.true_range,
                                     scale="log" if scale.scale == "log" else "linear")
        if any(c["verdict"] != MECHANICAL_MAX_VERDICT for c in (coverage, ticks)):
            raise ValueError(f"VIZ_COLORBAR_INVALID {ticks}")
        colors.append(dict(coverage=coverage, ticks=ticks))
    return dict(verdict=MECHANICAL_MAX_VERDICT.value, dpi_effective=dpi, content=content,
                text=text, colors=colors)


def _render_sheets(plan, png, backend, recon, style, vector_limits):
    from .composition import sheets
    from .layers import vector_maxima
    pages = sheets(plan, style["rows_per_sheet"])
    limits = vector_limits or vector_maxima(plan)
    out = dict(sheets=[], profiles={}, layers={}, views={}, rows_per_sheet=style["rows_per_sheet"])
    offset = 0
    for i, page in enumerate(pages):
        target = png if not i else png.with_name(f"{png.stem}.part-{i+1}.png")
        ids = [p.panel_id for p in page.spec.panels]
        letters = {k: v for k, v in style["panel_letters"].items() if k in ids}
        record = _draw(page, target, backend, reconstructions=recon,
                       style=dict(style, panel_letters=letters), vector_limits=limits)
        for j, pid in enumerate(ids):
            if record["layers"].get(pid, {}).get("display_grid"):
                grid = target.with_suffix(f".grid-{j}.bin")
                if i:
                    grid.rename(png.with_suffix(f".grid-{offset+j}.bin"))
        offset += len(ids)
        for key in ("layers", "views", "profiles"):
            out[key].update(record.pop(key))
        if recon:
            raw = target.with_name(target.stem+"-cell.png")
            raw_doc = _draw(page, raw, backend, style=dict(style, panel_letters=letters), vector_limits=limits, raw_view=True)
            record["cell_qc"] = _audit_pixels(page, raw, raw_doc)
        record.update(plan_sha256=page.plan_sha256, panel_ids=ids, image=target.name)
        out["sheets"].append(record)
    out["backend"] = out["sheets"][0]["backend"]
    out["print_qc"] = dict(out["sheets"][0]["print_qc"], sheets=[
        dict(panel_ids=p["panel_ids"], image=p["image"], print_qc=p["print_qc"]) for p in out["sheets"]])
    return out


def execute(plan: RenderPlan, root, figure_id="figure", *, backend=None, publication=None, inputs=None, document=None, vector_limits=None):
    """Publish a new standalone bundle only after checking the private stage."""
    from matplotlib import rc_context

    plan.verify()
    if not _FIGURE_ID_RE.fullmatch(figure_id) or ".." in figure_id:
        raise ValueError("invalid_figure_id")
    if hasattr(inputs, "analysis"):
        if backend not in (None, "matplotlib"):
            raise ValueError("VIZ_ANALYSIS_REQUIRES_MATPLOTLIB")
    elif backend not in (None, "pyvista", "paraview"):
        raise ValueError("VIZ_UNKNOWN_BACKEND")
    base = Path(root).resolve(strict=True)
    target = resolve_confined_path(figure_id, [base])
    if target.exists():
        raise FileExistsError(target)
    with TemporaryDirectory(dir=base) as temp:
        stage = Path(temp)/figure_id
        stage.mkdir()
        png = stage / f"{figure_id}.png"
        if hasattr(inputs, "analysis"):
            from .products import publish
            result = publish(plan, stage, figure_id, inputs, document, publication)
            inputs.verify()
            stage.rename(target)
            return dict(result, image_path=str(target/png.name), manifest_path=str(target/"figure_manifest.json"),
                        outputs=sorted(p.name for p in target.iterdir()))
        from contextlib import nullcontext
        from .mpl_helpers import print_style
        from .print_bundle import describe, reconstructions

        style_context = print_style(publication["preset"], publication) if publication else nullcontext()
        with style_context as style, rc_context({"text.usetex": False, "text.parse_math": False}):
            recon, details = reconstructions(plan, style, backend)
            if style and style.get("rows_per_sheet"):
                measurements = _render_sheets(plan, png, backend, recon, style, vector_limits)
            else:
                measurements = _draw(plan, png, backend, reconstructions=recon, style=style, vector_limits=vector_limits)
            if details:
                measurements["field_display"] = details
            if recon and not measurements.get("sheets"):
                raw = stage/(figure_id+"-cell.png")
                raw_doc = _draw(plan, raw, backend, style=style, vector_limits=vector_limits, raw_view=True)
                measurements["cell_qc"] = _audit_pixels(plan, raw, raw_doc)
        manifest = stage / "figure_manifest.json"
        entry = dict(figure_id=figure_id, image_rel_path=png.name, image_sha256=sha256_file(png))
        if publication:
            measurements["_statistics_style"] = style
            describe(plan, stage, figure_id, entry, document, inputs, measurements)
        manifest.write_text(json.dumps(dict(plan_sha256=plan.plan_sha256, figures=[entry],
                                            **measurements), allow_nan=False), encoding="utf-8")
        anchor = sha256_file(manifest)
        qc = figure_audit(plan, manifest, anchor)
        if inputs:
            inputs.verify()
        stage.rename(target)
    return dict(status="rendered", image_rendered=True, delivery_eligible=False, image_path=str(target/png.name),
                outputs=sorted(p.name for p in target.iterdir()), print_qc=measurements.get("print_qc"),
                image_sha256=entry["image_sha256"], manifest_path=str(target/manifest.name),
                manifest_sha256=anchor, plan_sha256=plan.plan_sha256, verdict=qc["verdict"], qc=qc)
