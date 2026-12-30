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
            ax.bar(np.arange(1, len(values)+1), values, color="#23637c")
            ax.set_ylabel(data.unit)
        else:
            ax.plot(_profile_x(data), values, lw=1.2, label=getattr(ref, "observation_id", "Difference"))
            ax.set(xlabel=data.x_unit, ylabel=data.unit)
            if kind == "convergence_curve" and min(values) > 0:
                ax.set_yscale("log")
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
        if axis.get_scale() == "linear":
            axis.set_major_locator(MaxNLocator(4))
        axis.label.set_size(font)
        axis.get_offset_text().set_size(font)
    ax.tick_params(labelsize=font)
    ax.tick_params(axis="x", pad=font)


def _spatial(ax, panel, data, mapper, spatial3d):
    from mpl_toolkits.mplot3d.art3d import Line3DCollection, Poly3DCollection

    q, values = np.array(data.points_m), np.array(data.values)
    kind = panel.renderer_id
    if q.ndim != 2 or q.shape[1] < (3 if spatial3d else 2):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    ax.set_axis_off()
    if spatial3d:
        if kind == "streamline_3d":
            if not data.paths:
                raise ValueError("VIZ_PATHS_REQUIRED")
            edges = np.array([(a, b) for path in data.paths for a, b in zip(path, path[1:])])
            ax.add_collection3d(Line3DCollection(q[edges], colors=mapper.to_rgba(values[edges].mean(1)),
                                                 linewidths=1.6))
        elif data.faces:
            colors = mapper.to_rgba([values[list(f)].mean() for f in data.faces])
            ax.add_collection3d(Poly3DCollection([q[list(f)] for f in data.faces], facecolors=colors,
                                                 edgecolors=colors, linewidths=.2))
        else:
            ax.scatter(*q.T, c=mapper.to_rgba(values), depthshade=False, s=6)
        ax.auto_scale_xyz(*q.T)
        spread = np.ptp(q, axis=0)
        ax.set_box_aspect(np.maximum(spread, spread.max()*.01), zoom=1.05)
        ax.set_proj_type("ortho")
        return
    if q.shape[1] == 3:
        # Rotate an oblique cut into its own plane without foreshortening it.
        centered = q-q.mean(0)
        if np.linalg.matrix_rank(centered) > 2:
            raise ValueError("VIZ_NONPLANAR_CONTOUR")
        if np.ptp(q[:, 2]):
            q = centered @ np.linalg.svd(centered, full_matrices=False)[2][:2].T
    x, y = q[:, 0], q[:, 1]
    ax.set_aspect("equal", adjustable="datalim")
    if kind == "vector_quiver":
        u, v = np.asarray(data.vectors).T[:2]
        ax.quiver(x, y, u, v, values, cmap=mapper.cmap, norm=mapper.norm, angles="xy")
    elif data.faces:
        triangles = [(c[0], a, b) for c in data.faces for a, b in zip(c[1:], c[2:])]
        ax.tripcolor(x, y, triangles, values, cmap=mapper.cmap, norm=mapper.norm, shading="gouraud")
        if kind == "mesh_slice":
            from matplotlib.collections import LineCollection
            ax.add_collection(LineCollection([q[list(c)+[c[0]], :2] for c in data.faces],
                                             linewidths=.35, colors="#182436"))
    elif kind == "mesh_slice":
        raise ValueError("VIZ_FACES_REQUIRED")
    else:
        ax.scatter(x, y, c=mapper.to_rgba(values), s=12)
    if panel.style.zoom:
        i = values.argmax() if panel.style.zoom == "maximum" else values.argmin()
        span = max(np.ptp(x), np.ptp(y))*.12
        ax.set(xlim=(x[i]-span, x[i]+span), ylim=(y[i]-span, y[i]+span))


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
    """Render point colors from the frozen S7 scale. The layout owns all annotations."""
    if backend == "pyvista" and not pyvista_offscreen_available():
        raise ValueError("PYVISTA_OPENGL_UNAVAILABLE")
    import pyvista as pv

    q = np.asarray(data.points_m, dtype=float)
    planar = panel.renderer_id == "contour_2d"
    if q.ndim != 2 or q.shape[1] < (2 if planar else 3):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if planar:
        if q.shape[1] == 3 and np.ptp(q[:, 2]):
            centered = q-q.mean(0)
            if np.linalg.matrix_rank(centered) > 2:
                raise ValueError("VIZ_NONPLANAR_CONTOUR")
            q = centered @ np.linalg.svd(centered, full_matrices=False)[2][:2].T
        q = np.column_stack([q[:, :2], np.zeros(len(q))])
    faces = [v for face in data.faces for v in (len(face), *face)]
    surface = pv.PolyData(q, faces=faces) if faces else pv.PolyData(q)
    surface.point_data["color"] = mapper.to_rgba(data.values, bytes=True)[:, :3]
    if backend == "paraview":
        from .paraview_exec import PVBatch, execute_pvbatch
        with TemporaryDirectory() as directory:
            root = Path(directory)
            surface.save(root/"surface.vtp")
            batch = PVBatch(input_path="surface.vtp", output_png="panel.png", field_name="color",
                            width_pt=size[0], height_pt=size[1], dpi=dpi, direct_rgb=True)
            receipt = execute_pvbatch(batch, root)
            if receipt.state != "rendered":
                raise ValueError(receipt.reason or "PV_RENDER_FAILED")
            with Image.open(root/"panel.png") as image:
                pixels = np.array(image)
    else:
        plotter = pv.Plotter(off_screen=True, window_size=[math.ceil(v*dpi/72) for v in size])
        try:
            plotter.set_background("white")
            plotter.add_mesh(surface, scalars="color", rgb=True, lighting=False, show_scalar_bar=False)
            plotter.enable_parallel_projection()
            if planar:
                plotter.view_xy()
            else:
                plotter.view_isometric()
            plotter.reset_camera()
            pixels = plotter.screenshot()
        finally:
            plotter.close()
    ax.set_axis_off()
    ax.imshow(pixels)


def _draw(plan, png, backend=None):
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
    axes, bars = [], {}
    scales = {s.group_id: s for s in plan.scales}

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
        if panel.title:
            offset = 3.8 if overlays or len(fields) > 1 else 1.1
            fig.text((x+w/2)/width, (y+h+font*offset)/height, panel.title, ha="center",
                     va="center", fontsize=font, parse_math=False)
        if panel.renderer_id in CHARTS:
            _chart(ax, panel, fields, overlays, font)
            continue
        scale = scales[box.group]
        log = scale.scale == "log"
        norm = (LogNorm if log else Normalize)(*scale.bounds)
        mapper = ScalarMappable(norm=norm, cmap=scale.colormap)
        if surface:
            if panel.style.zoom:
                raise ValueError("VIZ_BACKEND_ZOOM_UNSUPPORTED")
            _surface_image(ax, fields[0], mapper, panel, backend, (w, h), dpi)
        else:
            _spatial(ax, panel, fields[0], mapper, spatial3d)
        if box.draw_bar:
            cax = fig.add_axes(rect(x+w+font, y+font, font, h-2*font))
            cb = fig.colorbar(mapper, cax=cax)
            ticks = (np.geomspace if log else np.linspace)(*scale.bounds, 3)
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
            cb.ax.set_title(scale.unit, fontsize=font, pad=font)
            bars[box.group] = cb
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
    fig.clear()
    return dict(boxes=boxes, ticks=ticks, rois=rois)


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
        raise ValueError("VIZ_MANIFEST_DRIFT")
    layout = plan.spec.layout
    path = resolve_confined_path(doc["figures"][0]["image_rel_path"], [root], must_exist=True)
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
        uniform = box.group and next(s.constant_field for s in plan.scales if s.group_id == box.group)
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
                text=text, colors=colors, manifest=integrity)


def execute(plan: RenderPlan, root, figure_id="figure", *, backend=None):
    """Publish a new standalone bundle only after checking the private stage."""
    from matplotlib import rc_context

    plan.verify()
    if not _FIGURE_ID_RE.fullmatch(figure_id) or ".." in figure_id:
        raise ValueError("invalid_figure_id")
    if backend not in (None, "pyvista", "paraview"):
        raise ValueError("VIZ_UNKNOWN_BACKEND")
    base = Path(root).resolve(strict=True)
    target = resolve_confined_path(figure_id, [base])
    if target.exists():
        raise FileExistsError(target)
    with TemporaryDirectory(dir=base) as temp:
        stage = Path(temp)/figure_id
        stage.mkdir()
        png = stage / f"{figure_id}.png"
        with rc_context({"text.usetex": False, "text.parse_math": False}):
            measurements = _draw(plan, png, backend)
        manifest = stage / "figure_manifest.json"
        entry = dict(figure_id=figure_id, image_rel_path=png.name, image_sha256=sha256_file(png))
        manifest.write_text(json.dumps(dict(plan_sha256=plan.plan_sha256, figures=[entry],
                                            **measurements), allow_nan=False), encoding="utf-8")
        anchor = sha256_file(manifest)
        qc = figure_audit(plan, manifest, anchor)
        stage.rename(target)
    return dict(status="rendered", delivery_eligible=False, image_path=str(target/png.name),
                image_sha256=entry["image_sha256"], manifest_path=str(target/manifest.name),
                manifest_sha256=anchor, plan_sha256=plan.plan_sha256, verdict=qc["verdict"], qc=qc)
