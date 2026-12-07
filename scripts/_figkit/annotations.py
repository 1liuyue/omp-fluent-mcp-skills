"""Engineering annotation overlays, cross-panel callout connectors, and highlight boxes."""
from __future__ import annotations

import math
from typing import Any, Callable

import matplotlib.patheffects as patheffects
from matplotlib.patches import Circle, ConnectionPatch, FancyBboxPatch, Rectangle
import numpy as np


def draw_annotation_layer(
    ax,
    layer: dict[str, Any],
    *,
    check_linewidth: Callable[[Any, float], float],
    tracked_artists: list[tuple[str, Any]] | None = None,
    panel_index: int = 0,
    layer_index: int = 0,
) -> None:
    """Render one declarative annotation layer inside a 2D visual panel.

    Supported primitives:
    - ``line``: polyline + optional centered label
    - ``rect``: dashed/solid ROI rectangle + optional label
    - ``text`` + ``xy``: positioned text label
    - ``points`` / ``points_numbered``: sampling stations (with optional 1..N numbering)
    - ``circle``: single circle ``{center, radius}``
    - ``concentric_rings``: equal-area concentric rings ``{center, radius, n_rings}``
    - ``arrow``: directional arrow ``{start, end, label}``
    - ``dimension``: double-headed engineering dimension arrow ``{start, end, label}``
    - ``chord``: acoustic/traverse chord across a circular section ``{center, radius, angle_deg, offset_d}``
    - ``triad``: compact 2D coordinate triad widget ``{origin_axes, labels}``
    """
    label_bbox = (
        dict(boxstyle="round,pad=0.18", facecolor="white", edgecolor="none", alpha=0.84)
        if layer.get("bbox", True)
        else None
    )
    tag = f"panel_{panel_index}_ann_{layer_index}"

    if "line" in layer:
        points = np.asarray(layer["line"], dtype=float)
        use_axes = str(layer.get("coords", "data")).lower() == "axes"
        tr_coords = ax.transAxes if use_axes else ax.transData
        ax.plot(
            points[:, 0],
            points[:, 1],
            transform=tr_coords,
            color=layer.get("color", "#111111"),
            ls=layer.get("ls", "--"),
            lw=check_linewidth(layer.get("lw"), 1.3),
            zorder=5,
        )
        if layer.get("label"):
            pos = points.mean(axis=0)
            offset = layer.get("offset", (0.0, 0.0))
            txt = ax.text(
                float(pos[0]) + float(offset[0]),
                float(pos[1]) + float(offset[1]),
                layer["label"],
                color=layer.get("text_color", layer.get("color", "#111111")),
                fontsize=float(layer.get("fontsize", 7.5)),
                fontweight=layer.get("fontweight", "bold"),
                ha=layer.get("ha", "center"),
                va=layer.get("va", "center"),
                bbox=label_bbox,
                zorder=6,
            )
            if tracked_artists is not None:
                tracked_artists.append((tag, txt))
        return

    if "rect" in layer:
        rx, ry, rw, rh = [float(v) for v in layer["rect"]]
        use_axes = str(layer.get("coords", "data")).lower() == "axes"
        tr_coords = ax.transAxes if use_axes else ax.transData
        ax.add_patch(
            Rectangle(
                (rx, ry),
                rw,
                rh,
                transform=tr_coords,
                fill=bool(layer.get("fill", False)),
                facecolor=layer.get("facecolor", "none"),
                edgecolor=layer.get("color", "#111111"),
                linewidth=check_linewidth(layer.get("lw"), 1.0),
                linestyle=layer.get("ls", "--"),
                zorder=6,
            )
        )
        if layer.get("label"):
            lx, ly = [float(v) for v in layer.get("label_xy", (rx, ry))]
            off = layer.get("offset", (0.0, 0.0))
            txt = ax.text(
                lx + float(off[0]),
                ly + float(off[1]),
                layer["label"],
                transform=tr_coords,
                color=layer.get("text_color", layer.get("color", "#111111")),
                fontsize=float(layer.get("fontsize", 7.5)),
                fontweight=layer.get("fontweight", "bold"),
                ha=layer.get("ha", "left"),
                va=layer.get("va", "bottom"),
                bbox=label_bbox,
                zorder=7,
            )
            if tracked_artists is not None:
                tracked_artists.append((tag, txt))
        return

    if "callout_box" in layer:
        spec = layer["callout_box"]
        bx, by = [float(v) for v in spec["xy"]]
        use_axes = str(layer.get("coords", spec.get("coords", "axes"))).lower() == "axes"
        tr_coords = ax.transAxes if use_axes else ax.transData
        col = str(layer.get("color", "#111827"))
        lw = check_linewidth(layer.get("lw"), 0.75)
        ls = str(layer.get("ls", "--"))
        if spec.get("target") is not None:
            tx, ty = [float(v) for v in spec["target"]]
            ax.plot(
                [bx, tx],
                [by, ty],
                transform=tr_coords,
                color=str(spec.get("leader_color", col)),
                ls=str(spec.get("leader_ls", ls)),
                lw=check_linewidth(spec.get("leader_lw"), lw),
                zorder=6,
            )
        box_bbox = dict(
            boxstyle=f"round,pad={float(spec.get('pad', 0.24))},rounding_size={float(spec.get('rounding', 0.22))}",
            facecolor=str(spec.get("facecolor", "white")),
            edgecolor=col,
            linewidth=lw,
            linestyle=ls,
            alpha=float(spec.get("alpha", 0.96)),
        )
        txt = ax.text(
            bx,
            by,
            str(spec.get("text", "")),
            transform=tr_coords,
            color=str(layer.get("text_color", col)),
            fontsize=float(layer.get("fontsize", 7.4)),
            fontweight=str(layer.get("fontweight", "bold")),
            ha=str(layer.get("ha", "center")),
            va=str(layer.get("va", "center")),
            bbox=box_bbox,
            zorder=7,
        )
        if tracked_artists is not None:
            tracked_artists.append((tag, txt))
        return

    if "points" in layer or "points_numbered" in layer:
        raw_pts = layer.get("points_numbered") if "points_numbered" in layer else layer["points"]
        numbered = bool("points_numbered" in layer or layer.get("numbered", False))
        pts = np.asarray(raw_pts, dtype=float).reshape(-1, 2)
        if pts.size == 0:
            return
        if layer.get("connect", False):
            ax.plot(
                pts[:, 0],
                pts[:, 1],
                color=layer.get("line_color", layer.get("color", "#111111")),
                ls=layer.get("ls", "-"),
                lw=check_linewidth(layer.get("lw"), 0.85),
                zorder=5,
            )
        ax.scatter(
            pts[:, 0],
            pts[:, 1],
            s=float(layer.get("size", 18.0)),
            c=layer.get("color", "#111111"),
            edgecolors=layer.get("edgecolor", "white"),
            linewidths=float(layer.get("edge_lw", 0.55)),
            marker=str(layer.get("marker", "o")),
            zorder=6,
        )
        if numbered:
            start_num = int(layer.get("start_index", 1))
            off_x, off_y = [float(v) for v in layer.get("label_offset", (0.0, 0.0))]
            fs = float(layer.get("fontsize", 6.2))
            t_col = str(layer.get("text_color", "#111111"))
            halo_col = str(layer.get("halo_color", "white"))
            labels = layer.get("labels")
            for idx, (px, py) in enumerate(pts):
                lbl = str(labels[idx]) if (isinstance(labels, list) and idx < len(labels)) else str(start_num + idx)
                txt = ax.text(
                    float(px) + off_x,
                    float(py) + off_y,
                    lbl,
                    color=t_col,
                    fontsize=fs,
                    fontweight=layer.get("fontweight", "bold"),
                    ha=layer.get("ha", "left" if off_x > 0 else ("right" if off_x < 0 else "center")),
                    va=layer.get("va", "bottom" if off_y >= 0 else "top"),
                    path_effects=[patheffects.withStroke(linewidth=1.8, foreground=halo_col)],
                    zorder=7,
                )
                if tracked_artists is not None and layer.get("track_numbers", False):
                    tracked_artists.append((f"{tag}_pt_{idx}", txt))
        return

    if "circle" in layer:
        spec = layer["circle"]
        cx, cy = [float(v) for v in spec.get("center", (0.0, 0.0))]
        r = float(spec["radius"])
        ax.add_patch(
            Circle(
                (cx, cy),
                r,
                fill=bool(spec.get("fill", False)),
                facecolor=spec.get("facecolor", "none"),
                edgecolor=layer.get("color", "#111111"),
                linewidth=check_linewidth(layer.get("lw"), 0.85),
                linestyle=layer.get("ls", "--"),
                alpha=float(layer.get("alpha", 0.9)),
                zorder=5,
            )
        )
        return

    if "concentric_rings" in layer:
        spec = layer["concentric_rings"]
        cx, cy = [float(v) for v in spec.get("center", (0.0, 0.0))]
        radius = float(spec["radius"])
        n_rings = max(1, int(spec.get("n_rings", 4)))
        equal_area = bool(spec.get("equal_area", True))
        lw = check_linewidth(layer.get("lw"), 0.65)
        col = str(layer.get("color", "#222222"))
        ls = str(layer.get("ls", "--"))
        alpha = float(layer.get("alpha", 0.75))
        for i in range(1, n_rings + 1):
            frac = math.sqrt(i / n_rings) if equal_area else (i / n_rings)
            ax.add_patch(
                Circle(
                    (cx, cy),
                    radius * frac,
                    fill=False,
                    edgecolor=col,
                    linewidth=lw,
                    linestyle=ls,
                    alpha=alpha,
                    zorder=5,
                )
            )
        return

    if "chord" in layer:
        spec = layer["chord"]
        cx, cy = [float(v) for v in spec.get("center", (0.0, 0.0))]
        radius = float(spec["radius"])
        angle_rad = math.radians(float(spec.get("angle_deg", 0.0)))
        offset_d = float(spec.get("offset_d", 0.0))
        if abs(offset_d) < radius:
            half_len = math.sqrt(max(radius * radius - offset_d * offset_d, 0.0))
            dx, dy = math.cos(angle_rad), math.sin(angle_rad)
            nx, ny = -dy, dx
            mx, my = cx + offset_d * nx, cy + offset_d * ny
            p1 = (mx - half_len * dx, my - half_len * dy)
            p2 = (mx + half_len * dx, my + half_len * dy)
            ax.plot(
                [p1[0], p2[0]],
                [p1[1], p2[1]],
                color=layer.get("color", "#111111"),
                ls=layer.get("ls", "-"),
                lw=check_linewidth(layer.get("lw"), 1.25),
                zorder=6,
            )
            if layer.get("label"):
                off = layer.get("offset", (0.0, 0.0))
                txt = ax.text(
                    mx + float(off[0]),
                    my + float(off[1]),
                    str(layer["label"]),
                    color=layer.get("text_color", layer.get("color", "#111111")),
                    fontsize=float(layer.get("fontsize", 7.0)),
                    fontweight=layer.get("fontweight", "bold"),
                    ha="center",
                    va="center",
                    bbox=label_bbox,
                    zorder=7,
                )
                if tracked_artists is not None:
                    tracked_artists.append((tag, txt))
        return

    if "arrow" in layer or "dimension" in layer:
        is_dim = "dimension" in layer
        spec = layer["dimension"] if is_dim else layer["arrow"]
        start = tuple(float(v) for v in spec["start"])
        end = tuple(float(v) for v in spec["end"])
        use_axes = str(layer.get("coords", spec.get("coords", "data"))).lower() == "axes"
        tr_coords = ax.transAxes if use_axes else ax.transData
        lw = check_linewidth(layer.get("lw"), 0.95)
        col = str(layer.get("color", "#111111"))
        arrowstyle = str(spec.get("arrowstyle", "<->" if is_dim else "->"))
        ax.annotate(
            "",
            xy=end,
            xytext=start,
            xycoords=tr_coords,
            textcoords=tr_coords,
            arrowprops=dict(arrowstyle=arrowstyle, color=col, lw=lw, shrinkA=0, shrinkB=0),
            zorder=6,
        )
        lbl = spec.get("label") or layer.get("label")
        if lbl:
            mx, my = 0.5 * (start[0] + end[0]), 0.5 * (start[1] + end[1])
            off = layer.get("offset", (0.0, 0.0))
            txt = ax.text(
                mx + float(off[0]),
                my + float(off[1]),
                str(lbl),
                transform=tr_coords,
                color=layer.get("text_color", col),
                fontsize=float(layer.get("fontsize", 7.0)),
                fontweight=layer.get("fontweight", "bold"),
                ha=layer.get("ha", "center"),
                va=layer.get("va", "center"),
                rotation=float(layer.get("rotation", 0.0)),
                bbox=label_bbox,
                zorder=7,
            )
            if tracked_artists is not None:
                tracked_artists.append((tag, txt))
        return

    if "triad" in layer:
        spec = layer["triad"] if isinstance(layer["triad"], dict) else {}
        ox, oy = [float(v) for v in spec.get("origin_axes", (0.08, 0.10))]
        length = float(spec.get("length_axes", 0.12))
        labels = list(spec.get("labels", ("x", "y")))
        lw = check_linewidth(layer.get("lw"), 0.9)
        col = str(layer.get("color", "#111111"))
        fs = float(layer.get("fontsize", 6.8))
        ax.annotate(
            "",
            xy=(ox + length, oy),
            xytext=(ox, oy),
            xycoords=ax.transAxes,
            textcoords=ax.transAxes,
            arrowprops=dict(arrowstyle="->", color=col, lw=lw, shrinkA=0, shrinkB=0),
            zorder=7,
        )
        ax.annotate(
            "",
            xy=(ox, oy + length),
            xytext=(ox, oy),
            xycoords=ax.transAxes,
            textcoords=ax.transAxes,
            arrowprops=dict(arrowstyle="->", color=col, lw=lw, shrinkA=0, shrinkB=0),
            zorder=7,
        )
        ax.text(
            ox + length + 0.02,
            oy,
            str(labels[0]),
            transform=ax.transAxes,
            fontsize=fs,
            fontweight="bold",
            color=col,
            ha="left",
            va="center",
            zorder=7,
        )
        ax.text(
            ox,
            oy + length + 0.02,
            str(labels[1]),
            transform=ax.transAxes,
            fontsize=fs,
            fontweight="bold",
            color=col,
            ha="center",
            va="bottom",
            zorder=7,
        )
        return

    if "triad_3d" in layer:
        # Physical-inch aspect-compensated 3D isometric X-Y-Z triad matching camera azimuth/elevation.
        spec = layer["triad_3d"]
        ox, oy = float(spec.get("origin_axes", [0.22, 0.34])[0]), float(spec.get("origin_axes", [0.22, 0.34])[1])
        az = math.radians(float(spec.get("azimuth_deg", 62.0)))
        el = math.radians(float(spec.get("elevation_deg", 14.0)))
        arm_in = float(spec.get("arm_inches", 0.22))
        label_gap_in = float(spec.get("label_gap_inches", 0.048))
        labels = list(spec.get("labels", ("X", "Y", "Z")))
        lw = check_linewidth(layer.get("lw"), 0.85)
        col = str(layer.get("color", "#111827"))
        fs = float(layer.get("fontsize", 6.2))

        fig = ax.figure
        fig_w, fig_h = fig.get_size_inches()
        pos = ax.get_position()
        ax_w = max(float(fig_w * pos.width), 0.15)
        ax_h = max(float(fig_h * pos.height), 0.15)

        # Right-handed camera projection matching PyVista camera at (r*cos(az), r*sin(az), z_el) looking toward origin:
        # Screen-right = (-sin(az), cos(az), 0); Screen-up = (-sin(el)*cos(az), -sin(el)*sin(az), cos(el))
        # Basis vectors (X, Y, Z) projected onto (screen_x, screen_y)
        proj = [
            (-math.sin(az), -math.sin(el) * math.cos(az)),  # +X
            (math.cos(az), -math.sin(el) * math.sin(az)),   # +Y
            (0.0, math.cos(el)),                            # +Z
        ]
        # Scale each projected arm in physical inches so Z/X/Y look crisp and balanced
        for (px, py), lbl in zip(proj, labels):
            norm = math.hypot(px, py)
            if norm < 1e-6:
                continue
            # Preserve true perspective foreshortening with a minimum visual floor of 0.62
            vis_scale = max(0.62, norm)
            ux, uy = px / norm, py / norm
            dx_ax = (ux * vis_scale * arm_in) / ax_w
            dy_ax = (uy * vis_scale * arm_in) / ax_h
            ax.annotate(
                "",
                xy=(ox + dx_ax, oy + dy_ax),
                xytext=(ox, oy),
                xycoords=ax.transAxes,
                textcoords=ax.transAxes,
                arrowprops=dict(arrowstyle="->", color=col, lw=lw, shrinkA=0, shrinkB=0),
                annotation_clip=False,
                zorder=8,
            )
            tx = ox + dx_ax + (ux * label_gap_in) / ax_w
            ty = oy + dy_ax + (uy * label_gap_in) / ax_h
            ha = "center" if abs(ux) < 0.35 else ("left" if ux > 0 else "right")
            va = "center" if abs(uy) < 0.35 else ("bottom" if uy > 0 else "top")
            ax.text(
                tx,
                ty,
                str(lbl),
                transform=ax.transAxes,
                fontsize=fs,
                fontweight="bold",
                color=col,
                ha=ha,
                va=va,
                clip_on=False,
                zorder=8,
            )
        return

    if "polar_edge_arrow" in layer:
        # Semantic outer-rim radial inflow/direction arrow anchored safely outside a circular cross-section
        spec = layer["polar_edge_arrow"]
        cx, cy = float(spec.get("center", [0.0, 0.0])[0]), float(spec.get("center", [0.0, 0.0])[1])
        rad = float(spec.get("radius", 3.0))
        ang = math.radians(float(spec.get("angle_deg", 0.0)))
        r_start = rad * float(spec.get("r_start_frac", 1.24))
        r_end = rad * float(spec.get("r_end_frac", 1.05))
        col = str(layer.get("color", "#0072B2"))
        lw = check_linewidth(layer.get("lw"), 1.0)
        fs = float(layer.get("fontsize", 6.2))
        sx, sy = cx + r_start * math.cos(ang), cy + r_start * math.sin(ang)
        ex, ey = cx + r_end * math.cos(ang), cy + r_end * math.sin(ang)
        ax.annotate(
            "",
            xy=(ex, ey),
            xytext=(sx, sy),
            xycoords=ax.transData,
            textcoords=ax.transData,
            arrowprops=dict(arrowstyle="->", color=col, lw=lw, shrinkA=0, shrinkB=0),
            annotation_clip=False,
            zorder=8,
        )
        lbl = spec.get("label") or layer.get("label")
        if lbl:
            r_mid = 0.5 * (r_start + r_end)
            tang_off = rad * float(spec.get("label_tangent_frac", 0.14))
            lx = cx + r_mid * math.cos(ang) - tang_off * math.sin(ang)
            ly = cy + r_mid * math.sin(ang) + tang_off * math.cos(ang)
            ax.text(
                lx,
                ly,
                str(lbl),
                transform=ax.transData,
                fontsize=fs,
                fontweight="bold",
                color=col,
                ha="center",
                va="bottom",
                clip_on=False,
                zorder=8,
            )
        return

    if "text" in layer and "xy" in layer:
        use_axes = str(layer.get("coords", "data")).lower() == "axes"
        txt = ax.text(
            float(layer["xy"][0]),
            float(layer["xy"][1]),
            layer["text"],
            transform=(ax.transAxes if use_axes else ax.transData),
            color=layer.get("color", "#111111"),
            fontsize=float(layer.get("fontsize", 7.5)),
            fontweight=layer.get("fontweight", "bold"),
            ha=layer.get("ha", "left"),
            va=layer.get("va", "center"),
            bbox=label_bbox,
            zorder=6,
        )
        if tracked_artists is not None:
            tracked_artists.append((tag, txt))


def draw_callout_connectors(
    fig,
    axes_list: list[Any],
    connectors: list[dict[str, Any]],
    *,
    check_linewidth: Callable[[Any, float], float],
) -> None:
    """Draw cross-panel dashed leader lines connecting Panel A to Panel B (Measurement Fig. 1/3/7)."""
    for item in connectors:
        src_idx = int(item["from_panel"])
        dst_idx = int(item["to_panel"])
        if not (0 <= src_idx < len(axes_list)) or not (0 <= dst_idx < len(axes_list)):
            raise ValueError(f"callout_connector panel index out of range: {item!r}")
        ax_a = axes_list[src_idx]
        ax_b = axes_list[dst_idx]
        coords_a = str(item.get("from_coords", "axes fraction"))
        coords_b = str(item.get("to_coords", "axes fraction"))
        lw = check_linewidth(item.get("lw"), 0.85)
        color = str(item.get("color", "#333333"))
        ls = str(item.get("ls", "--"))
        pairs = item.get("pairs")
        if pairs:
            endpoints = [(tuple(p[0]), tuple(p[1])) for p in pairs]
        else:
            endpoints = [(tuple(item["from_xy"]), tuple(item["to_xy"]))]
        for xy_a, xy_b in endpoints:
            conn = ConnectionPatch(
                xyA=(float(xy_a[0]), float(xy_a[1])),
                coordsA=coords_a,
                axesA=ax_a,
                xyB=(float(xy_b[0]), float(xy_b[1])),
                coordsB=coords_b,
                axesB=ax_b,
                color=color,
                linewidth=lw,
                linestyle=ls,
                arrowstyle=str(item.get("arrowstyle", "-")),
                zorder=8,
            )
            conn.set_clip_on(False)
            fig.add_artist(conn)


def draw_highlight_boxes(
    fig,
    axes_list: list[Any],
    boxes: list[dict[str, Any]],
    *,
    check_linewidth: Callable[[Any, float], float],
) -> None:
    """Draw figure-space dashed highlight boxes framing recommended panel subsets (Measurement Fig. 12)."""
    if not boxes:
        return
    fig.canvas.draw()
    for item in boxes:
        indices = [int(i) for i in item["panels"]]
        if not indices or any(i < 0 or i >= len(axes_list) for i in indices):
            raise ValueError(f"highlight_box panels out of range: {item!r}")
        bboxes = [axes_list[i].get_position() for i in indices]
        pad = float(item.get("pad", 0.012))
        pad_l = float(item.get("pad_left", pad))
        pad_r = float(item.get("pad_right", pad))
        pad_t = float(item.get("pad_top", pad))
        pad_b = float(item.get("pad_bottom", pad))
        x0 = min(b.x0 for b in bboxes) - pad_l
        y0 = min(b.y0 for b in bboxes) - pad_b
        x1 = max(b.x1 for b in bboxes) + pad_r
        y1 = max(b.y1 for b in bboxes) + pad_t
        lw = check_linewidth(item.get("lw"), 1.2)
        color = str(item.get("color", "#D55E00"))
        ls = str(item.get("ls", "--"))
        patch = FancyBboxPatch(
            (x0, y0),
            max(x1 - x0, 1e-4),
            max(y1 - y0, 1e-4),
            boxstyle=f"round,pad=0.0,rounding_size={float(item.get('rounding', 0.008))}",
            transform=fig.transFigure,
            fill=False,
            edgecolor=color,
            linewidth=lw,
            linestyle=ls,
            zorder=9,
            clip_on=False,
        )
        fig.add_artist(patch)
        if item.get("label"):
            l_pos = str(item.get("label_pos", "top_left")).lower()
            if l_pos == "border_top_center":
                tx, ty, ha, va = 0.5 * (x0 + x1), y1, "center", "center"
            elif l_pos == "border_bottom_center":
                tx, ty, ha, va = 0.5 * (x0 + x1), y0, "center", "center"
            elif l_pos == "bottom_right":
                tx, ty, ha, va = x1 - 0.004, y0 - 0.004, "right", "top"
            elif l_pos == "bottom_left":
                tx, ty, ha, va = x0 + 0.006, y0 - 0.004, "left", "top"
            elif l_pos == "top_right":
                tx, ty, ha, va = x1 - 0.006, y1 + 0.004, "right", "bottom"
            elif l_pos == "inside_top_right":
                tx, ty, ha, va = x1 - 0.008, y1 - 0.006, "right", "top"
            else:
                tx, ty, ha, va = x0 + 0.006, y1 + 0.004, "left", "bottom"
            fig.text(
                tx,
                ty,
                str(item["label"]),
                transform=fig.transFigure,
                color=color,
                fontsize=float(item.get("fontsize", 7.5)),
                fontweight="bold",
                ha=ha,
                va=va,
                bbox=dict(boxstyle="round,pad=0.18", facecolor="white", edgecolor="none", alpha=0.96),
                zorder=10,
            )


def draw_table_grid(
    fig,
    axes_list: list[Any],
    cbar_axes: list[Any],
    spec: dict[str, Any] | bool,
    *,
    check_linewidth: Callable[[Any, float], float],
) -> None:
    """Draw a unified outer frame and continuous shared internal dividers (Measurement Fig. 8/9)."""
    if not spec or not axes_list:
        return
    cfg = spec if isinstance(spec, dict) else {}
    if not cfg.get("enabled", True):
        return
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    inv_fig = fig.transFigure.inverted()

    panel_pos = [ax.get_position() for ax in axes_list]
    tight_boxes = []
    for ax in axes_list:
        try:
            tb = ax.get_tightbbox(renderer).transformed(inv_fig)
            tight_boxes.append(tb)
        except Exception:
            tight_boxes.append(ax.get_position())

    include_cbar = bool(cfg.get("include_colorbar", True)) and bool(cbar_axes)
    cbar_tights = []
    if include_cbar:
        for cax in cbar_axes:
            try:
                cbar_tights.append(cax.get_tightbbox(renderer).transformed(inv_fig))
            except Exception:
                cbar_tights.append(cax.get_position())

    all_boxes = tight_boxes + cbar_tights
    pad = float(cfg.get("outer_pad", 0.008))
    pad_l = float(cfg.get("pad_left", pad))
    pad_r = float(cfg.get("pad_right", pad))
    pad_t = float(cfg.get("pad_top", pad))
    pad_b = float(cfg.get("pad_bottom", pad))

    x0 = max(0.002, min(b.x0 for b in all_boxes) - pad_l)
    x1 = min(0.998, max(b.x1 for b in all_boxes) + pad_r)
    y0 = max(0.002, min(b.y0 for b in all_boxes) - pad_b)
    y1 = min(0.998, max(b.y1 for b in all_boxes) + pad_t)

    outer_color = str(cfg.get("color", "#111827"))
    outer_lw = check_linewidth(cfg.get("linewidth"), 0.95)
    inner_color = str(cfg.get("inner_color", "#374151"))
    inner_lw = check_linewidth(cfg.get("inner_linewidth"), 0.65)

    # Outer unified frame
    fig.add_artist(
        Rectangle(
            (x0, y0),
            x1 - x0,
            y1 - y0,
            transform=fig.transFigure,
            fill=False,
            edgecolor=outer_color,
            linewidth=outer_lw,
            zorder=9,
            clip_on=False,
        )
    )

    from matplotlib.lines import Line2D

    # Determine divider between panel zone and bottom/top colorbar band
    panel_zone_y0 = y0
    panel_zone_y1 = y1
    if include_cbar and cbar_tights:
        p_min_y = min(b.y0 for b in tight_boxes)
        p_max_y = max(b.y1 for b in tight_boxes)
        cb_max_y = max(b.y1 for b in cbar_tights)
        cb_min_y = min(b.y0 for b in cbar_tights)
        if cb_max_y < p_min_y + 0.02:
            y_cb_div = 0.5 * (p_min_y + cb_max_y)
            panel_zone_y0 = y_cb_div
            fig.add_artist(
                Line2D([x0, x1], [y_cb_div, y_cb_div], transform=fig.transFigure, color=inner_color, lw=inner_lw, zorder=9, clip_on=False)
            )
        elif cb_min_y > p_max_y - 0.02:
            y_cb_div = 0.5 * (p_max_y + cb_min_y)
            panel_zone_y1 = y_cb_div
            fig.add_artist(
                Line2D([x0, x1], [y_cb_div, y_cb_div], transform=fig.transFigure, color=inner_color, lw=inner_lw, zorder=9, clip_on=False)
            )

    if not cfg.get("draw_inner", True):
        return

    # Find distinct vertical gaps between non-overlapping columns
    xs_right = sorted({round(b.x1, 3) for b in panel_pos})
    v_divs: list[float] = []
    for xr in xs_right:
        next_lefts = [b.x0 for b in panel_pos if b.x0 >= xr - 0.002]
        if not next_lefts:
            continue
        xl = min(next_lefts)
        if xl < xr - 0.002:
            continue
        x_mid = 0.5 * (xr + xl)
        # Skip if any panel spans across x_mid
        if any(b.x0 + 0.005 < x_mid < b.x1 - 0.005 for b in panel_pos):
            continue
        if not v_divs or abs(x_mid - v_divs[-1]) > 0.02:
            v_divs.append(x_mid)
            fig.add_artist(
                Line2D([x_mid, x_mid], [panel_zone_y0, panel_zone_y1], transform=fig.transFigure, color=inner_color, lw=inner_lw, zorder=9, clip_on=False)
            )

    # Find distinct horizontal gaps between rows; clip line horizontally so it does not cut across full-height spanning panels
    ys_top = sorted({round(b.y1, 3) for b in panel_pos})
    h_divs: list[float] = []
    for yt in ys_top:
        next_bots = [b.y0 for b in panel_pos if b.y0 >= yt - 0.002]
        if not next_bots:
            continue
        yb = min(next_bots)
        if yb < yt - 0.002:
            continue
        y_mid = 0.5 * (yt + yb)
        if h_divs and abs(y_mid - h_divs[-1]) <= 0.02:
            continue
        # Panels spanning across y_mid block the horizontal line in their x range
        span_left = x0
        span_right = x1
        for b in panel_pos:
            if b.y0 + 0.005 < y_mid < b.y1 - 0.005:
                # Find the nearest vertical divider on the side of this spanning panel
                right_divs = [vd for vd in v_divs if vd >= b.x1 - 0.005]
                left_divs = [vd for vd in v_divs if vd <= b.x0 + 0.005]
                if right_divs and b.x0 - x0 < x1 - b.x1:
                    span_left = max(span_left, min(right_divs))
                elif left_divs:
                    span_right = min(span_right, max(left_divs))
        if span_right - span_left > 0.05:
            h_divs.append(y_mid)
            fig.add_artist(
                Line2D([span_left, span_right], [y_mid, y_mid], transform=fig.transFigure, color=inner_color, lw=inner_lw, zorder=9, clip_on=False)
            )
