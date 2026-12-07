"""Parallel, cache-aware CFD publication figure suite engine (v2.0).

Decouples heavy Layer-1 CFF extraction (cached by content key) from fast Layer-2
parallel Matplotlib composition, 4-Pass QA auditing, and HTML review board generation.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import html
import json
import math
from pathlib import Path
import sys
import time
from typing import Any

from .theme import apply_theme_to_recipe, load_theme

SCRIPTS_DIR = Path(__file__).resolve().parents[1]


def _render_and_audit_worker(task: dict[str, Any]) -> dict[str, Any]:
    """Isolated worker for ProcessPoolExecutor: renders one figure and runs 4-Pass audit."""
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import figure_composer as fc
    import journal_figure_audit as jfa

    t0 = time.perf_counter()
    fig_id = task["fig_id"]
    recipe_path = Path(task["recipe_path"])
    publisher = str(task.get("publisher", "elsevier"))
    column = str(task.get("column", "2col"))
    preview_out = Path(task["preview_out"])

    out_pdf = fc.render(recipe_path)
    audit = jfa.audit_figure(out_pdf, publisher=publisher, column=column, preview_out=preview_out)
    png_path = out_pdf.with_suffix(".png")
    return {
        "fig_id": fig_id,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "pdf": str(out_pdf),
        "png": str(png_path),
        "preview": str(preview_out),
        "status": audit["status"],
        "issues": audit["issues"],
        "warnings": audit["warnings"],
        "column": column,
    }


def _equal_area_points_2d(
    cx: float, cy: float, r: float, angle_deg: float, n_rings: int = 4, *, full_diameter: bool = True
) -> list[list[float]]:
    ang = math.radians(angle_deg)
    dx, dy = math.cos(ang), math.sin(ang)
    radii = [r * math.sqrt((2 * k - 1) / (2 * n_rings)) for k in range(1, n_rings + 1)]
    pts: list[list[float]] = []
    if full_diameter:
        for rv in reversed(radii):
            pts.append([round(cx - rv * dx, 4), round(cy - rv * dy, 4)])
    for rv in radii:
        pts.append([round(cx + rv * dx, 4), round(cy + rv * dy, 4)])
    return pts


def _rel(target: str | Path, base_dir: Path) -> str:
    """Return a clean POSIX path (relative when under common drive, else absolute)."""
    t = Path(target).resolve()
    try:
        return t.relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        return t.as_posix()


def build_chimney_suite_recipes(
    manifest: dict[str, Any],
    figs_dir: Path,
    theme: dict[str, Any],
    *,
    include_swirl_angle: bool = True,
) -> list[dict[str, Any]]:
    """Build semantic fig01..fig07 declarative recipes from cached Layer-1 manifest + theme."""
    cache_dir = Path(manifest["cache_dir"])
    slices_dir = cache_dir / "slices"
    assets_dir = cache_dir / "assets"
    cam_az = float(manifest.get("camera_azimuth_deg", 62.0))
    slice_meta = manifest["slice_meta"]
    loc_meta = manifest["locator_meta"]
    stream_meta = manifest["stream_meta"]
    mesh_meta = manifest["mesh_meta"]
    rms = manifest["pitot_rms_errors_pct"]
    us_err = manifest["ultrasonic_z45_errors_pct"]
    us_planes = manifest["us_planes"]
    us_z = float(manifest.get("featured_z", 45.0))
    is_cn = str(theme.get("name", "")).lower().startswith("thesis-cn")

    preset_2col = str(theme.get("journal_preset_2col", "elsevier-2col"))
    preset_15col = str(theme.get("journal_preset_1_5col", "elsevier-1.5col"))
    formats = list(theme.get("formats", ["pdf", "png", "tiff"]))
    c_flow = str(theme.get("colors", {}).get("accent_flow", "#0072B2"))
    c_call = str(theme.get("colors", {}).get("accent_callout", "#C0392B"))
    c_ink = str(theme.get("colors", {}).get("ink", "#111827"))

    items: list[dict[str, Any]] = []

    # --- fig01_geometry_mesh (Measurement Fig. 1) ---
    mboxes = mesh_meta["zoom_boxes"]
    m_y_top = float(mesh_meta.get("y_top_frac", 0.91))
    m_xc = float(mesh_meta.get("stack_x_frac", 0.56))
    m_b = mboxes[1]
    mesh_hero_anns = [
        {"arrow": {"start": [max(0.02, m_b[0] - 0.18), m_b[1] + 0.055], "end": [max(0.12, m_b[0] - 0.03), m_b[1] + 0.055], "coords": "axes"}, "color": c_flow, "lw": 1.1, "label": "Inlet", "offset": [-0.04, 0.032], "fontsize": 6.4, "bbox": False},
        {"arrow": {"start": [m_xc, m_y_top + 0.010], "end": [m_xc, min(0.988, m_y_top + 0.070)], "coords": "axes"}, "color": c_flow, "lw": 1.1, "label": "Outlet", "offset": [0.22, 0.0], "fontsize": 6.8, "bbox": False},
        {"dimension": {"start": [0.80, 0.04], "end": [0.80, m_y_top], "coords": "axes", "arrowstyle": "<->"}, "color": c_ink, "lw": 0.85},
        {"text": "H = 210 m", "xy": [0.84, 0.52], "coords": "axes", "fontsize": 6.2, "color": c_ink, "ha": "left", "va": "center", "bbox": False},
        {"triad_3d": {"azimuth_deg": cam_az, "elevation_deg": 14.0, "origin_axes": [0.22, 0.52], "arm_inches": 0.21, "labels": ["X", "Y", "Z"]}, "color": c_ink, "lw": 0.85, "fontsize": 6.2},
    ]
    for bi, mb in enumerate(mboxes):
        mesh_hero_anns.append({
            "rect": mb, "coords": "axes", "color": c_call, "lw": 0.95, "ls": "--",
            "label": ["(a)", "(b)"][bi], "label_xy": [mb[0] - 0.03, mb[1] + mb[3]],
            "ha": "right", "va": "top", "fontsize": 7.5, "bbox": False,
        })
    mesh_sec_anns = [
        {"arrow": {"start": [0.85, 0.86], "end": [0.73, 0.72], "coords": "axes"}, "color": c_ink, "lw": 0.75, "bbox": False},
        {"text": "Prism BL", "xy": [0.86, 0.87], "coords": "axes", "fontsize": 6.1, "color": c_ink, "ha": "center", "va": "bottom", "bbox": False},
        {"text": "Hexcore", "xy": [0.22, 0.30], "coords": "axes", "fontsize": 6.2, "color": "#1F2937", "ha": "center", "va": "center", "bbox": True},
    ]
    mesh_elbow_anns = [
        {
            "text": f"Total: {mesh_meta['n_cells']:,} cells\nPolyhedra: {mesh_meta['n_polyhedra']:,}\nHexcore: {mesh_meta['n_hexcore']:,}",
            "xy": [0.03, 0.96], "coords": "axes", "fontsize": 6.1, "color": c_ink,
            "ha": "left", "va": "top", "bbox": True,
        }
    ]
    connectors_01 = [
        {"from_panel": 0, "to_panel": bi + 1, "color": c_call, "lw": 0.9, "ls": "--", "pairs": [[[mb[0] + mb[2], mb[1] + mb[3]], [0.0, 1.0]], [[mb[0] + mb[2], mb[1]], [0.0, 0.0]]]}
        for bi, mb in enumerate(mboxes)
    ]
    items.append({
        "fig_id": "fig01_geometry_mesh",
        "column": "1.5col",
        "recipe": {
            "archetype": "hero_callout",
            "journal_preset": preset_15col,
            "print_inches": [5.51, 4.65],
            "formats": formats,
            "output": "fig01_geometry_mesh.pdf",
            "captions_out": "captions.md",
            "caption": f"Computational domain (+Y inlet facing viewer) and poly-hexcore mesh ({mesh_meta['n_cells']:,} cells: {mesh_meta['n_polyhedra']:,} polyhedra, {mesh_meta['n_hexcore']:,} hexcore): (a) watertight cross-section volume mesh at z = {int(us_z)} m, and (b) inlet elbow surface mesh.",
            "layout": {"rows": 2, "cols": 2, "width_ratios": [0.95, 1.45], "wspace": 0.16, "hspace": 0.16},
            "style": {"axis_mode": "clean"},
            "table_grid": {"enabled": True, "draw_inner": False, "color": c_ink, "linewidth": 0.85, "outer_pad": 0.010, "include_colorbar": False},
            "callout_connectors": connectors_01,
            "panels": [
                {"kind": "image", "path": _rel(assets_dir / "mesh_hero_3d.png", figs_dir), "grid": {"row": 0, "col": 0, "rowspan": 2, "colspan": 1}, "panel_label": False, "title": "3D Chimney Geometry" if not is_cn else "三维烟囱计算域", "title_pos": "top", "title_fontsize": 8.0, "title_weight": "bold", "annotations": mesh_hero_anns},
                {"kind": "image", "path": _rel(assets_dir / "mesh_zoom_section.png", figs_dir), "grid": {"row": 0, "col": 1, "rowspan": 1, "colspan": 1}, "panel_label": False, "title": f"(a) Poly-hexcore & boundary-layer mesh (z = {int(us_z)} m)", "title_pos": "top", "title_pad": 3.0, "title_fontsize": 7.2, "title_weight": "bold", "axis_mode": "framed_minimal", "annotations": mesh_sec_anns},
                {"kind": "image", "path": _rel(assets_dir / "mesh_zoom_elbow.png", figs_dir), "grid": {"row": 1, "col": 1, "rowspan": 1, "colspan": 1}, "panel_label": False, "title": "(b) Inlet elbow surface mesh (z = 0–32 m)", "title_pos": "top", "title_pad": 3.0, "title_fontsize": 7.2, "title_weight": "bold", "axis_mode": "framed_minimal", "annotations": mesh_elbow_anns},
            ],
        },
    })

    # --- fig02_streamlines_axial (Measurement Fig. 7) ---
    zboxes = stream_meta["zoom_boxes"]
    c_box = zboxes[2]
    s_y_top = float(stream_meta.get("y_top_frac", 0.91))
    s_xc = float(stream_meta.get("stack_x_frac", 0.56))
    hero_anns = [
        {"arrow": {"start": [max(0.06, c_box[0] - 0.15), c_box[1] + 0.055], "end": [max(0.16, c_box[0] - 0.015), c_box[1] + 0.055], "coords": "axes"}, "color": c_flow, "lw": 1.1, "label": "Inlet", "offset": [0.02, 0.032], "fontsize": 6.6, "bbox": False},
        {"arrow": {"start": [s_xc, s_y_top + 0.010], "end": [s_xc, min(0.988, s_y_top + 0.070)], "coords": "axes"}, "color": c_flow, "lw": 1.1, "label": "Outlet", "offset": [0.24, 0.0], "fontsize": 6.8, "bbox": False},
        {"triad_3d": {"azimuth_deg": cam_az, "elevation_deg": 14.0, "origin_axes": [0.22, 0.52], "arm_inches": 0.21, "labels": ["X", "Y", "Z"]}, "color": c_ink, "lw": 0.85, "fontsize": 6.2},
    ]
    for bi, zb in enumerate(zboxes):
        hero_anns.append({
            "rect": zb, "coords": "axes", "color": c_call, "lw": 0.95, "ls": "--",
            "label": ["(a)", "(b)", "(c)"][bi], "label_xy": [zb[0] - 0.03, zb[1] + zb[3]],
            "ha": "right", "va": "top", "fontsize": 7.4, "bbox": False,
        })
    zoom_titles = ["(a) Upper (162–182 m)", "(b) Mid-swirl (76–96 m)", "(c) Inlet bend (0–32 m)"]
    hero_panels = [
        {"kind": "image", "path": _rel(assets_dir / "streamlines_hero_3d.png", figs_dir), "grid": {"row": 0, "col": 0, "rowspan": 3, "colspan": 1}, "panel_label": False, "title": "3D Streamlines", "title_pos": "top", "title_fontsize": 8.0, "title_weight": "bold", "annotations": hero_anns}
    ]
    for zi in range(3):
        hero_panels.append({
            "kind": "image", "path": _rel(assets_dir / f"streamlines_zoom_{zi}.png", figs_dir),
            "grid": {"row": zi, "col": 1, "rowspan": 1, "colspan": 1}, "panel_label": False,
            "title": zoom_titles[zi], "title_pos": "top", "title_pad": 3.0, "title_fontsize": 7.0, "title_weight": "bold",
            "axis_mode": "framed_minimal",
        })
    hero_panels.append({
        "kind": "visual", "time": "steady", "region": "axial_y0",
        "title": "(d) y = 0 m", "title_pos": "top", "title_fontsize": 7.8, "title_weight": "bold", "panel_label": False,
        "plane": "xz", "axis_mode": "left_only", "ylabel": "$z$ (m)", "outline_color": "#1F2937", "outline_lw": 0.70, "pad_fraction": 0.03,
        "grid": {"row": 0, "col": 2, "rowspan": 3, "colspan": 1},
        "layers": [
            {"type": "contour", "data": _rel(slices_dir / "axial_y0.npz", figs_dir), "field": "velocity_magnitude", "unit": "m/s", "range": [0.0, 24.0], "bar_label": "Velocity Magnitude (m/s)"},
            {"type": "isoline", "data": _rel(slices_dir / "axial_y0.npz", figs_dir), "field": "velocity_magnitude", "levels": [4.0, 8.0, 12.0, 16.0, 20.0, 22.0], "color": "#1F2937", "linewidth": 0.52, "alpha": 0.52, "clabel": False},
            {"type": "annotation", "rect": [-3.6, 0.5, 7.2, 19.0], "coords": "data", "color": c_call, "lw": 0.9, "ls": "--", "label": "Bend swirl", "label_xy": [5.0, 24.5], "ha": "left", "va": "bottom", "fontsize": 6.1, "bbox": False},
        ],
    })
    hero_panels.append({
        "kind": "visual", "time": "steady", "region": "axial_x0",
        "title": "(e) x = 0 m", "title_pos": "top", "title_fontsize": 7.8, "title_weight": "bold", "panel_label": False,
        "plane": "yz", "outline_color": "#1F2937", "outline_lw": 0.70, "pad_fraction": 0.03,
        "grid": {"row": 0, "col": 3, "rowspan": 3, "colspan": 1},
        "layers": [
            {"type": "contour", "data": _rel(slices_dir / "axial_x0.npz", figs_dir), "field": "velocity_magnitude", "unit": "m/s", "range": [0.0, 24.0], "bar_label": "Velocity Magnitude (m/s)"},
            {"type": "isoline", "data": _rel(slices_dir / "axial_x0.npz", figs_dir), "field": "velocity_magnitude", "levels": [4.0, 8.0, 12.0, 16.0, 20.0, 22.0], "color": "#1F2937", "linewidth": 0.52, "alpha": 0.52, "clabel": False},
        ],
    })
    connectors_02 = [
        {"from_panel": 0, "to_panel": bi + 1, "color": c_call, "lw": 0.85, "ls": "--", "pairs": [[[zb[0] + zb[2], zb[1] + zb[3]], [0.0, 1.0]], [[zb[0] + zb[2], zb[1]], [0.0, 0.0]]]}
        for bi, zb in enumerate(zboxes)
    ]
    items.append({
        "fig_id": "fig02_streamlines_axial",
        "column": "1.5col",
        "recipe": {
            "archetype": "hero_callout",
            "journal_preset": preset_15col,
            "print_inches": [5.51, 5.15],
            "formats": formats,
            "output": "fig02_streamlines_axial.pdf",
            "captions_out": "captions.md",
            "caption": "Three-dimensional internal streamlines (+Y inlet facing viewer) and orthogonal axial velocity contours over [0, 24] m/s: (a) upper developed flow, (b) mid-stack swirling core, (c) inlet bend impingement, and (d, e) longitudinal slices at y = 0 m and x = 0 m.",
            "layout": {"rows": 3, "cols": 4, "width_ratios": [1.02, 1.28, 0.72, 0.42], "wspace": 0.08, "hspace": 0.16},
            "style": {
                "discrete_levels": 12,
                "shared_colorbar": True,
                "colorbar_shrink": 0.86,
                "colorbar_aspect": 38.0,
                "colorbar_pad": 0.032,
                "cbar_ticks": [0.0, 4.0, 8.0, 12.0, 16.0, 20.0, 24.0],
                "axis_mode": "clean",
            },
            "table_grid": {"enabled": True, "draw_inner": False, "color": c_ink, "linewidth": 0.85, "outer_pad": 0.010, "include_colorbar": True},
            "callout_connectors": connectors_02,
            "panels": hero_panels,
        },
    })

    # Shared 3D locator annotations helper for fig03 (velocity) & fig04 (swirl angle)
    z_map = {float(k): float(v) for k, v in loc_meta["z_axes_y"].items()}
    y_bot, y_mid, y_top = z_map.get(25.0, 0.16), z_map.get(105.0, 0.50), z_map.get(185.0, 0.84)
    y_rim = float(loc_meta.get("y_top_frac", 0.91))
    shaft_l = float(loc_meta.get("shaft_x_left_frac", 0.52))
    shaft_c = float(loc_meta.get("stack_x_frac", 0.58))
    shaft_r = float(loc_meta.get("shaft_x_right_frac", 0.64))
    arrow_x = min(0.88, shaft_r + 0.10)
    box_x = max(0.18, shaft_l - 0.24)
    locator_anns = [
        {"dimension": {"start": [arrow_x, y_bot], "end": [arrow_x, y_top], "coords": "axes", "arrowstyle": "<->"}, "color": c_ink, "lw": 0.95},
        {"callout_box": {"xy": [box_x, y_top], "target": [shaft_l - 0.01, y_top], "text": "z = 185 m"}, "coords": "axes", "color": c_ink, "lw": 0.7, "ls": "--", "fontsize": 6.8},
        {"callout_box": {"xy": [box_x, y_mid], "target": [shaft_l - 0.01, y_mid], "text": "z = 105 m"}, "coords": "axes", "color": c_ink, "lw": 0.7, "ls": "--", "fontsize": 6.8},
        {"callout_box": {"xy": [box_x, y_bot], "target": [shaft_l - 0.01, y_bot], "text": "z = 25 m"}, "coords": "axes", "color": c_ink, "lw": 0.7, "ls": "--", "fontsize": 6.8},
        {"arrow": {"start": [0.10, 0.095], "end": [0.30, 0.095], "coords": "axes"}, "color": c_flow, "lw": 1.15, "label": "Inlet", "offset": [0.0, -0.038], "fontsize": 6.8, "bbox": False},
        {"arrow": {"start": [shaft_c, y_rim + 0.010], "end": [shaft_c, min(0.988, y_rim + 0.072)], "coords": "axes"}, "color": c_flow, "lw": 1.15, "label": "Outlet", "offset": [0.22, 0.0], "fontsize": 6.8, "bbox": False},
        {"triad_3d": {"azimuth_deg": cam_az, "elevation_deg": 14.0, "origin_axes": [0.22, 0.34], "arm_inches": 0.22, "labels": ["X", "Y", "Z"]}, "color": c_ink, "lw": 0.85, "fontsize": 6.4},
    ]

    def _build_locator_matrix(
        fig_id: str,
        field: str,
        unit: str,
        bar_label: str,
        v_range: list[float],
        discrete_levels: int,
        cbar_ticks: list[float],
        iso_levels: list[float],
        clabel_fmt: str,
        caption: str,
        extra_isoline: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        panels = [
            {"kind": "image", "path": _rel(assets_dir / "locator_3d.png", figs_dir), "grid": {"row": 0, "col": 0, "rowspan": 3, "colspan": 1}, "panel_label": False, "annotations": locator_anns}
        ]
        for idx, meta in enumerate(slice_meta):
            r_idx, c_idx = divmod(idx, 3)
            zv = int(meta["origin"][2])
            npz_rel = _rel(slices_dir / f"slice_z{zv}.npz", figs_dir)
            layers: list[dict[str, Any]] = [
                {"type": "contour", "data": npz_rel, "field": field, "unit": unit, "range": v_range, "bar_label": bar_label},
                {
                    "type": "isoline", "data": npz_rel, "field": field,
                    "levels": iso_levels, "color": "#1F2937", "linewidth": 0.55, "alpha": 0.65,
                    "clabel": True, "clabel_fmt": clabel_fmt, "clabel_fontsize": 6.1,
                    "clabel_upright": True, "clabel_min_wall_fraction": 0.14, "clabel_min_spacing": 0.18,
                },
            ]
            if extra_isoline is not None:
                el = dict(extra_isoline)
                el["data"] = npz_rel
                el["field"] = field
                layers.append(el)
            if idx == 0:
                layers.append({
                    "type": "annotation",
                    "polar_edge_arrow": {"center": meta["center"], "radius": meta["radius"], "angle_deg": 0.0, "r_start_frac": 1.25, "r_end_frac": 1.05, "label": "Inlet"},
                    "color": c_flow, "lw": 1.0, "fontsize": 6.2,
                })
            if idx == len(slice_meta) - 1:
                layers.append({
                    "type": "annotation",
                    "triad": {"origin_axes": [0.84, 0.04], "length_axes": 0.11, "labels": ["X", "Y"]},
                    "color": "#111111", "lw": 0.85, "fontsize": 6.3,
                })
            panels.append({
                "kind": "visual", "time": "steady", "region": f"{field}_z{zv}",
                "title": f"z = {zv} m", "title_pos": "inside_top_center", "title_y": 0.99,
                "title_bbox": False, "title_fontsize": 7.5, "title_weight": "bold", "panel_label": False,
                "outline_color": "#1F2937", "outline_lw": 0.75, "pad_fraction": 0.14,
                "grid": {"row": r_idx, "col": c_idx + 1},
                "layers": layers,
            })
        return {
            "fig_id": fig_id,
            "column": "2col",
            "recipe": {
                "archetype": "locator_matrix",
                "journal_preset": preset_2col,
                "print_inches": [7.48, 5.10],
                "formats": formats,
                "output": f"{fig_id}.pdf",
                "captions_out": "captions.md",
                "caption": caption,
                "layout": {"rows": 3, "cols": 4, "width_ratios": [1.02, 1.0, 1.0, 1.0], "wspace": 0.04, "hspace": 0.04},
                "style": {
                    "discrete_levels": discrete_levels,
                    "shared_colorbar": True,
                    "colorbar_shrink": 0.78,
                    "colorbar_aspect": 44.0,
                    "colorbar_pad": 0.032,
                    "cbar_ticks": cbar_ticks,
                    "axis_mode": "clean",
                },
                "table_grid": {"enabled": True, "color": c_ink, "linewidth": 0.95, "inner_color": "#4B5563", "inner_linewidth": 0.60, "outer_pad": 0.008, "include_colorbar": True},
                "panels": panels,
            },
        }

    # --- fig03_velocity_matrix (Measurement Fig. 8) ---
    items.append(_build_locator_matrix(
        "fig03_velocity_matrix",
        field="velocity_magnitude", unit="m/s", bar_label="Velocity Magnitude (m/s)",
        v_range=[12.0, 24.0], discrete_levels=12, cbar_ticks=[12.0, 14.0, 16.0, 18.0, 20.0, 22.0, 24.0],
        iso_levels=[14.0, 16.0, 17.5, 18.5, 19.5, 21.0, 22.0], clabel_fmt="%.1f",
        caption="Velocity magnitude distributions from z = 25 m to z = 185 m under high-load operation, anchored to the 3D translucent chimney locator (+Y inlet facing viewer).",
    ))

    # --- fig04_swirl_angle_matrix (Measurement Fig. 9 + EN ISO 16911-1 15 deg limit) ---
    if include_swirl_angle:
        items.append(_build_locator_matrix(
            "fig04_swirl_angle_matrix",
            field="flow_deviation_angle", unit="°", bar_label="Flow Deviation Angle (°)",
            v_range=[0.0, 30.0], discrete_levels=10, cbar_ticks=[0.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0],
            iso_levels=[5.0, 10.0, 20.0, 25.0], clabel_fmt="%.0f",
            caption="Flow deviation (swirl) angle distributions from z = 25 m to z = 185 m (Measurement Fig. 9 convention). Crimson dashed isoline marks the 15° EN ISO 16911-1 / HJ 75 Pitot compliance limit.",
            extra_isoline={"type": "isoline", "levels": [15.0], "color": c_call, "linewidth": 0.95, "linestyles": "dashed", "alpha": 0.95, "clabel": True, "clabel_fmt": "%.0f°", "clabel_fontsize": 6.2, "clabel_upright": True, "clabel_min_wall_fraction": 0.10, "clabel_min_spacing": 0.16},
        ))

    # --- fig05_pitot_layouts (Measurement Fig. 12) ---
    m45 = next((m for m in slice_meta if abs(float(m["origin"][2]) - us_z) < 0.5), slice_meta[1])
    cx, cy, rad = m45["center"][0], m45["center"][1], m45["radius"]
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
    scheme_panels = []
    npz45 = _rel(slices_dir / f"slice_z{int(us_z)}.npz", figs_dir)
    for s_idx, (title, key, spec_list, is_cross) in enumerate(pitot_schemes):
        all_pts: list[list[float]] = []
        for ang, n_r, full_d in spec_list:
            all_pts.extend(_equal_area_points_2d(cx, cy, rad * 0.96, ang, n_rings=n_r, full_diameter=full_d))
        layers_s: list[dict[str, Any]] = [
            {"type": "contour", "data": npz45, "field": "velocity_magnitude", "unit": "m/s", "range": [12.0, 24.0], "bar_label": "Velocity Magnitude (m/s)"},
            {"type": "annotation", "points": all_pts, "connect": False, "color": "#111111" if not is_cross else c_call, "edgecolor": "#FFFFFF", "edge_lw": 0.60, "size": 14.0},
        ]
        if s_idx == 0:
            layers_s.append({"type": "annotation", "triad": {"origin_axes": [0.02, 0.03], "length_axes": 0.12, "labels": ["X", "Y"]}, "color": "#111111", "lw": 0.8, "fontsize": 6.3})
            layers_s.append({"type": "annotation", "polar_edge_arrow": {"center": [cx, cy], "radius": rad, "angle_deg": 0.0, "r_start_frac": 1.24, "r_end_frac": 1.05, "label": "Inlet"}, "color": c_flow, "lw": 0.95, "fontsize": 6.1})
        scheme_panels.append({
            "kind": "visual", "time": "steady", "region": f"pitot_{s_idx}",
            "title": f"{title}\nRMS {rms[key]:.1f}%", "title_pos": "bottom", "title_pad": 3.5,
            "title_fontsize": 6.8, "title_weight": "bold",
            "outline_color": "#1F2937", "outline_lw": 0.80, "pad_fraction": 0.085,
            "layers": layers_s,
        })
    items.append({
        "fig_id": "fig05_pitot_layouts",
        "column": "2col",
        "recipe": {
            "archetype": "scheme_matrix",
            "journal_preset": preset_2col,
            "print_inches": [7.48, 4.35],
            "formats": formats,
            "output": "fig05_pitot_layouts.pdf",
            "captions_out": "captions.md",
            "caption": f"Pitot-tube equal-area traverse layouts on the z = {int(us_z)} m cross-section (Measurement Fig. 12 convention): (a)–(d) single-radius 4-pt, (e)–(f) full-diameter 8-pt, and (g)–(h) recommended orthogonal 8-pt/16-pt cross layouts.",
            "panel_labels": True, "panel_label_pos": "bottom_inline",
            "layout": {"rows": 2, "cols": 4, "hspace": 0.28, "wspace": 0.08},
            "style": {
                "discrete_levels": 12, "shared_colorbar": True,
                "colorbar_shrink": 0.62, "colorbar_aspect": 42.0, "colorbar_pad": 0.050,
                "cbar_ticks": [12.0, 14.0, 16.0, 18.0, 20.0, 22.0, 24.0],
                "axis_mode": "clean",
            },
            "highlight_boxes": [{"panels": [6, 7], "color": c_call, "ls": "--", "lw": 1.35, "pad": 0.014, "pad_top": 0.012, "pad_bottom": 0.064, "label": "Recommended", "label_pos": "border_top_center"}],
            "panels": scheme_panels,
        },
    })

    # --- fig06_pitot_axial_error (Measurement Fig. 2/4/13) ---
    y_lim_abs = max(6.0, math.ceil(float(manifest["pitot_error_max_abs"]) * 1.15))
    err_csv_rel = _rel(manifest["pitot_errors_csv"], figs_dir)
    items.append({
        "fig_id": "fig06_pitot_axial_error",
        "column": "2col",
        "recipe": {
            "archetype": "validation_xy",
            "journal_preset": preset_2col,
            "print_inches": [7.48, 3.15],
            "formats": formats,
            "output": "fig06_pitot_axial_error.pdf",
            "captions_out": "captions.md",
            "caption": "Axial evolution of Pitot-traverse relative flow-rate error from z = 25 m to z = 185 m: (a) single-radius 4-point layouts exhibiting helical phase oscillation, and (b) full-diameter and orthogonal 8-pt/16-pt cross layouts collapsing error above z = 45 m.",
            "panel_labels": True, "panel_label_pos": "outside", "panel_label_xy": [0.0, 1.03],
            "layout": {"rows": 1, "cols": 2, "wspace": 0.14},
            "style": {"axis_mode": "boxed", "redundant_encoding": True},
            "panels": [
                {
                    "kind": "curve", "title": "Single-radius 4-point Pitot layouts",
                    "xlabel": "Elevation $z$ (m)", "ylabel": "Relative Velocity Error (%)",
                    "xlim": [20.0, 190.0], "ylim": [-y_lim_abs, y_lim_abs],
                    "legend_loc": "upper right", "legend_fontsize": 6.6,
                    "reference_bands": [{"ymin": -1.0, "ymax": 1.0, "color": "#CBD5E1", "alpha": 0.42, "label": "±1% band"}],
                    "reference_lines": [{"y": 0.0, "color": "#374151", "ls": "--", "lw": 0.8}, {"x": us_z, "color": "#6B7280", "ls": ":", "lw": 0.85}],
                    "series": [
                        {"kind": "xy", "data": err_csv_rel, "x": "z_m", "y": "r0", "label": f"0° radius (RMS {rms['r0']:.1f}%)", "color": "#0072B2", "marker": "o", "ls": "-"},
                        {"kind": "xy", "data": err_csv_rel, "x": "z_m", "y": "r90", "label": f"90° radius (RMS {rms['r90']:.1f}%)", "color": "#D55E00", "marker": "s", "ls": "--"},
                        {"kind": "xy", "data": err_csv_rel, "x": "z_m", "y": "r180", "label": f"180° radius (RMS {rms['r180']:.1f}%)", "color": "#009E73", "marker": "^", "ls": "-."},
                        {"kind": "xy", "data": err_csv_rel, "x": "z_m", "y": "r270", "label": f"270° radius (RMS {rms['r270']:.1f}%)", "color": "#CC79A7", "marker": "D", "ls": ":"},
                    ],
                },
                {
                    "kind": "curve", "title": "Full-diameter & orthogonal cross Pitot layouts",
                    "xlabel": "Elevation $z$ (m)", "ylabel": "Relative Velocity Error (%)",
                    "xlim": [20.0, 190.0], "ylim": [-y_lim_abs, y_lim_abs],
                    "legend_loc": "upper right", "legend_fontsize": 6.6,
                    "reference_bands": [{"ymin": -1.0, "ymax": 1.0, "color": "#CBD5E1", "alpha": 0.42, "label": "±1% band"}],
                    "reference_lines": [{"y": 0.0, "color": "#374151", "ls": "--", "lw": 0.8}, {"x": us_z, "color": "#6B7280", "ls": ":", "lw": 0.85}],
                    "series": [
                        {"kind": "xy", "data": err_csv_rel, "x": "z_m", "y": "p0", "label": f"Primary 0°–180° (RMS {rms['p0']:.1f}%)", "color": "#56B4E9", "marker": "v", "ls": "--"},
                        {"kind": "xy", "data": err_csv_rel, "x": "z_m", "y": "p90", "label": f"Secondary 90°–270° (RMS {rms['p90']:.1f}%)", "color": "#E69F00", "marker": "P", "ls": "-."},
                        {"kind": "xy", "data": err_csv_rel, "x": "z_m", "y": "c8", "label": f"8-pt cross (RMS {rms['c8']:.1f}%)", "color": c_ink, "marker": "s", "ls": "-", "lw": 1.6},
                        {"kind": "xy", "data": err_csv_rel, "x": "z_m", "y": "c16", "label": f"16-pt cross (RMS {rms['c16']:.1f}%)", "color": c_call, "marker": "o", "ls": "-", "lw": 1.8},
                    ],
                },
            ],
        },
    })

    # --- fig07_ultrasonic_paths (Measurement Fig. 14 + Fig. 16-17) ---
    p0, p90, pin = us_planes["d0_0deg"], us_planes["d0_90deg"], us_planes["gj_p309"]
    items.append({
        "fig_id": "fig07_ultrasonic_paths",
        "column": "2col",
        "recipe": {
            "archetype": "oblique_plane_paths",
            "journal_preset": preset_2col,
            "print_inches": [7.48, 5.05],
            "formats": formats,
            "output": "fig07_ultrasonic_paths.pdf",
            "captions_out": "captions.md",
            "caption": f"Ultrasonic transit-time flowmeter acoustic-path layouts centered at z = {int(us_z)} m (Measurement Fig. 14 & Fig. 16–17 convention): (a)–(c) 3D translucent chimney segments with vertical chord planes and 45° beams, and (d)–(f) 2D rectangular acoustic-path-plane velocity contours with Gauss-Jacobi 4-path quadrature errors.",
            "layout": {"rows": 2, "cols": 3, "wspace": 0.10, "hspace": 0.15},
            "style": {
                "discrete_levels": 12, "shared_colorbar": True,
                "colorbar_shrink": 0.68, "colorbar_aspect": 42.0, "colorbar_pad": 0.042,
                "cbar_ticks": [12.0, 14.0, 16.0, 18.0, 20.0, 22.0, 24.0],
                "axis_mode": "clean",
            },
            "table_grid": {"enabled": True, "draw_inner": False, "color": c_ink, "linewidth": 0.85, "outer_pad": 0.010, "include_colorbar": True},
            "panels": [
                {"kind": "image", "path": _rel(assets_dir / "us_3d_single.png", figs_dir), "grid": {"row": 0, "col": 0}, "panel_label": False, "title": "(a) Single-path 3D plane (d/R = 0)", "title_pos": "top", "title_pad": 3.0, "title_fontsize": 7.2, "title_weight": "bold", "axis_mode": "clean"},
                {"kind": "image", "path": _rel(assets_dir / "us_3d_dual.png", figs_dir), "grid": {"row": 0, "col": 1}, "panel_label": False, "title": "(b) Dual-path 3D planes (d/R = ±0.500)", "title_pos": "top", "title_pad": 3.0, "title_fontsize": 7.2, "title_weight": "bold", "axis_mode": "clean"},
                {
                    "kind": "image", "path": _rel(assets_dir / "us_3d_four.png", figs_dir), "grid": {"row": 0, "col": 2}, "panel_label": False,
                    "title": "(c) Four-path Gauss-Jacobi (d/R = ±0.309, ±0.809)", "title_pos": "top", "title_pad": 3.0, "title_fontsize": 7.0, "title_weight": "bold", "axis_mode": "clean",
                    "annotations": [{"triad_3d": {"azimuth_deg": cam_az, "elevation_deg": 14.0, "origin_axes": [1.21, 0.14], "arm_inches": 0.18, "labels": ["X", "Y", "Z"]}, "color": c_ink, "lw": 0.85, "fontsize": 6.1}],
                },
                {
                    "kind": "visual", "time": "steady", "region": "us_0_d0", "grid": {"row": 1, "col": 0}, "panel_label": False,
                    "title": f"(d) Single-path 0° plane (Err {us_err['single_0deg']:+.1f}%)", "title_pos": "top", "title_pad": 3.0, "title_fontsize": 7.0, "title_weight": "bold",
                    "axis_mode": "left_only", "ylabel": "$z$ (m)", "outline_color": "#1F2937", "outline_lw": 0.8, "pad_fraction": 0.02,
                    "layers": [
                        {"type": "contour", "data": _rel(slices_dir / "us_0_d0.npz", figs_dir), "field": "velocity_magnitude", "unit": "m/s", "range": [12.0, 24.0], "bar_label": "Velocity Magnitude (m/s)"},
                        {"type": "isoline", "data": _rel(slices_dir / "us_0_d0.npz", figs_dir), "field": "velocity_magnitude", "levels": [14.0, 16.0, 18.0, 20.0, 22.0], "color": "#1F2937", "linewidth": 0.52, "alpha": 0.45, "clabel": False},
                        {"type": "annotation", "points": [[-p0["chord_half_width"] * 0.96, us_z - p0["beam_dz_half"]], [p0["chord_half_width"] * 0.96, us_z + p0["beam_dz_half"]]], "connect": True, "color": "#111111", "line_color": "#111111", "edgecolor": "#FFFFFF", "size": 16.0, "lw": 1.6},
                        {"type": "annotation", "triad": {"origin_axes": [0.76, 0.05], "length_axes": 0.14, "labels": ["X", "Z"]}, "color": "#111111", "lw": 0.85, "fontsize": 6.1},
                    ],
                },
                {
                    "kind": "visual", "time": "steady", "region": "us_90_d0", "grid": {"row": 1, "col": 1}, "panel_label": False,
                    "title": f"(e) Single-path 90° plane (Err {us_err['single_90deg']:+.1f}%)", "title_pos": "top", "title_pad": 3.0, "title_fontsize": 7.0, "title_weight": "bold",
                    "axis_mode": "clean", "outline_color": "#1F2937", "outline_lw": 0.8, "pad_fraction": 0.02,
                    "layers": [
                        {"type": "contour", "data": _rel(slices_dir / "us_90_d0.npz", figs_dir), "field": "velocity_magnitude", "unit": "m/s", "range": [12.0, 24.0], "bar_label": "Velocity Magnitude (m/s)"},
                        {"type": "isoline", "data": _rel(slices_dir / "us_90_d0.npz", figs_dir), "field": "velocity_magnitude", "levels": [14.0, 16.0, 18.0, 20.0, 22.0], "color": "#1F2937", "linewidth": 0.52, "alpha": 0.45, "clabel": False},
                        {"type": "annotation", "points": [[-p90["chord_half_width"] * 0.96, us_z - p90["beam_dz_half"]], [p90["chord_half_width"] * 0.96, us_z + p90["beam_dz_half"]]], "connect": True, "color": "#111111", "line_color": "#111111", "edgecolor": "#FFFFFF", "size": 16.0, "lw": 1.6},
                        {"type": "annotation", "triad": {"origin_axes": [0.76, 0.05], "length_axes": 0.14, "labels": ["Y", "Z"]}, "color": "#111111", "lw": 0.85, "fontsize": 6.1},
                    ],
                },
                {
                    "kind": "visual", "time": "steady", "region": "us_4path_x", "grid": {"row": 1, "col": 2}, "panel_label": False,
                    "title": f"(f) 4-path X-beam plane (Gauss-Jacobi Err {us_err['four_path_gauss_jacobi_x']:+.1f}%)", "title_pos": "top", "title_pad": 3.0, "title_fontsize": 6.7, "title_weight": "bold",
                    "axis_mode": "clean", "outline_color": "#1F2937", "outline_lw": 0.8, "pad_fraction": 0.02,
                    "layers": [
                        {"type": "contour", "data": _rel(slices_dir / "us_0_p309.npz", figs_dir), "field": "velocity_magnitude", "unit": "m/s", "range": [12.0, 24.0], "bar_label": "Velocity Magnitude (m/s)"},
                        {"type": "isoline", "data": _rel(slices_dir / "us_0_p309.npz", figs_dir), "field": "velocity_magnitude", "levels": [14.0, 16.0, 18.0, 20.0, 22.0], "color": "#1F2937", "linewidth": 0.52, "alpha": 0.45, "clabel": False},
                        {"type": "annotation", "points": [[-pin["chord_half_width"] * 0.96, us_z - pin["beam_dz_half"]], [pin["chord_half_width"] * 0.96, us_z + pin["beam_dz_half"]]], "connect": True, "color": c_call, "line_color": c_call, "edgecolor": "#FFFFFF", "size": 16.0, "lw": 1.6},
                        {"type": "annotation", "points": [[-pin["chord_half_width"] * 0.96, us_z + pin["beam_dz_half"]], [pin["chord_half_width"] * 0.96, us_z - pin["beam_dz_half"]]], "connect": True, "color": c_call, "line_color": c_call, "edgecolor": "#FFFFFF", "size": 16.0, "lw": 1.6},
                        {"type": "annotation", "triad": {"origin_axes": [0.76, 0.05], "length_axes": 0.14, "labels": ["X", "Z"]}, "color": "#111111", "lw": 0.85, "fontsize": 6.1},
                    ],
                },
            ],
        },
    })

    for item in items:
        item["recipe"] = apply_theme_to_recipe(item["recipe"], theme)
    return items


def generate_review_board_html(summary: dict[str, Any], out_html: Path) -> Path:
    """Emit a self-contained zero-dependency HTML QA review board for rapid visual sign-off."""
    cards: list[str] = []
    qa_dir = out_html.parent.resolve()
    for fig in summary.get("figures", []):
        st = fig["status"]
        badge_bg = "#16A34A" if st == "EVIDENCE-COMPLETE" else ("#D97706" if st == "WARN" else "#DC2626")
        png_rel = _rel(fig["png"], qa_dir)
        prev_rel = _rel(fig["preview"], qa_dir)
        issues_txt = ", ".join(fig.get("issues") or []) or "None"
        warn_txt = ", ".join(fig.get("warnings") or []) or "None"
        cards.append(
            f"""
            <section class="card">
              <div class="card-head">
                <h2>{html.escape(fig['fig_id'])}</h2>
                <span class="badge" style="background:{badge_bg}">{html.escape(st)}</span>
                <span class="meta">{fig['column']} &middot; {fig['elapsed_s']}s &middot; issues: {html.escape(issues_txt)} &middot; warnings: {html.escape(warn_txt)}</span>
              </div>
              <div class="img-grid">
                <div><div class="lbl">Final Publication PNG</div><img src="{html.escape(png_rel)}" alt="{html.escape(fig['fig_id'])}"/></div>
                <div><div class="lbl">Accessibility Strip (Original | Grayscale | Deuteranopia)</div><img src="{html.escape(prev_rel)}" alt="preview"/></div>
              </div>
            </section>"""
        )

    angle_rows = "".join(
        f"<tr><td>z = {int(m['origin'][2])} m</td><td>{m.get('angle_mean', '-')}°</td><td>{m.get('angle_max', '-')}°</td><td>{m.get('angle_pct_le_15', '-')}%</td></tr>"
        for m in summary.get("swirl_angle_by_elevation", [])
    )
    html_doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>CFD Figure Suite QA Review Board</title>
<style>
  body{{font-family:system-ui,-apple-system,Arial,sans-serif;margin:0;padding:24px;background:#F8FAFC;color:#0F172A}}
  h1{{margin:0 0 8px;font-size:22px}} .sub{{color:#475569;margin-bottom:20px;font-size:13px}}
  .kpi{{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px}}
  .kpi div{{background:#fff;border:1px solid #E2E8F0;border-radius:8px;padding:10px 14px;font-size:13px}}
  .card{{background:#fff;border:1px solid #E2E8F0;border-radius:10px;padding:16px;margin-bottom:18px}}
  .card-head{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}}
  .card-head h2{{margin:0;font-size:16px}} .badge{{color:#fff;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700}}
  .meta{{color:#64748B;font-size:12px}} .img-grid{{display:grid;grid-template-columns:1.25fr 1fr;gap:14px;align-items:start}}
  .img-grid img{{width:100%;height:auto;border:1px solid #CBD5E1;border-radius:6px;background:#fff}}
  .lbl{{font-size:11px;font-weight:600;color:#475569;margin-bottom:4px}}
  table{{border-collapse:collapse;background:#fff;border:1px solid #E2E8F0;font-size:12px;margin-bottom:20px}}
  th,td{{padding:6px 10px;border:1px solid #E2E8F0;text-align:right}} th{{background:#F1F5F9;text-align:center}}
</style></head><body>
<h1>CFD Publication Figure Suite QA Review Board (v2.0)</h1>
<div class="sub">Run: {html.escape(summary['out_dir'])} &middot; Theme: {html.escape(summary['theme'])} &middot; Cache hit: {summary['cache_hit']} &middot; Extract: {summary['extract_elapsed_s']}s &middot; Compose+QA: {summary['compose_elapsed_s']}s &middot; Batch: <b>{html.escape(summary['batch_audit'][0])}</b></div>
<div class="kpi">
  <div><b>Pitot 16-pt Cross RMS:</b> {summary['pitot_rms_errors_pct']['c16']}%</div>
  <div><b>Ultrasonic 4-Path GJ Err:</b> {summary['ultrasonic_z45_errors_pct']['four_path_gauss_jacobi_x']:+.2f}%</div>
  <div><b>Ultrasonic 90° Single Err:</b> {summary['ultrasonic_z45_errors_pct']['single_90deg']:+.2f}%</div>
  <div><b>Total Figures:</b> {len(summary['figures'])}</div>
</div>
<table><thead><tr><th>Elevation</th><th>Mean Angle</th><th>Max Angle</th><th>Area &le; 15° (ISO 16911-1)</th></tr></thead><tbody>{angle_rows}</tbody></table>
{''.join(cards)}
</body></html>"""
    out_html.write_text(html_doc, encoding="utf-8")
    return out_html


def run_chimney_suite(
    case_path: str | Path,
    out_root: str | Path,
    cache_root: str | Path,
    *,
    theme_spec: str | Path | dict[str, Any] | None = "measurement-elsevier",
    only: list[str] | None = None,
    force_extract: bool = False,
    workers: int = 4,
    include_swirl_angle: bool = True,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """End-to-end Layer-1 cached extraction + Layer-2 parallel compose, 4-Pass QA, and HTML board."""
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import cff_slice_batch as cff
    import journal_figure_audit as jfa

    t_total = time.perf_counter()
    theme = load_theme(theme_spec)
    extract_spec = {
        "camera_azimuth_deg": float(theme.get("camera_azimuth_deg", 62.0)),
        "z_levels": [25.0, 45.0, 65.0, 85.0, 105.0, 125.0, 145.0, 165.0, 185.0],
        "featured_z": 45.0,
        "ultrasonic_height": 10.0,
        "streamline_zoom_ranges": [[162.0, 182.0], [76.0, 96.0], [0.0, 32.0]],
        "elbow_z_range": [0.0, 32.0],
    }
    manifest = cff.extract_suite_cache(case_path, cache_root, extract_spec, force=force_extract)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = Path(out_dir).resolve() if out_dir else (Path(out_root).resolve() / f"measurement-suite-v2-{stamp}")
    figs_dir = run_dir / "figures"
    qa_dir = run_dir / "qa"
    figs_dir.mkdir(parents=True, exist_ok=True)
    qa_dir.mkdir(parents=True, exist_ok=True)

    all_items = build_chimney_suite_recipes(manifest, figs_dir, theme, include_swirl_angle=include_swirl_angle)
    if only:
        wanted = {s.strip() for s in only if s.strip()}
        selected = [it for it in all_items if it["fig_id"] in wanted]
        if not selected:
            raise ValueError(f"--only matched no figures; available: {[it['fig_id'] for it in all_items]}")
    else:
        selected = all_items

    tasks: list[dict[str, Any]] = []
    for it in selected:
        rec_copy = dict(it["recipe"])
        rec_copy.pop("captions_out", None)
        rp = figs_dir / f"recipe_{it['fig_id']}.json"
        rp.write_text(json.dumps(rec_copy, indent=2), encoding="utf-8")
        tasks.append({
            "fig_id": it["fig_id"],
            "recipe_path": str(rp),
            "publisher": str(theme.get("publisher", "elsevier")),
            "column": it["column"],
            "preview_out": str(qa_dir / f"{it['fig_id']}_preview.png"),
        })

    t_comp = time.perf_counter()
    results: list[dict[str, Any]] = []
    max_w = max(1, min(int(workers), len(tasks)))
    if max_w == 1:
        for tk in tasks:
            results.append(_render_and_audit_worker(tk))
    else:
        with ProcessPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_render_and_audit_worker, tk) for tk in tasks]
            for fut in as_completed(futs):
                results.append(fut.result())

    order_map = {it["fig_id"]: idx for idx, it in enumerate(selected)}
    results.sort(key=lambda r: order_map[r["fig_id"]])

    # Race-free, ordered, idempotent captions.md export in main process
    from .presets import export_captions_md

    captions_path = figs_dir / "captions.md"
    for it in selected:
        rec = it["recipe"]
        export_captions_md(
            captions_path,
            stem=it["fig_id"],
            caption=rec.get("caption"),
            panels=rec.get("panels") or [],
            journal_preset=rec.get("journal_preset"),
        )
    if only:
        batch_aud = {"status": "SKIPPED_ON_ONLY", "batch_warnings": []}
    else:
        batch_aud = jfa.audit_batch(figs_dir, publisher=str(theme.get("publisher", "elsevier")))
    compose_elapsed = round(time.perf_counter() - t_comp, 2)

    summary = {
        "schema": "figure-suite-v2",
        "out_dir": str(run_dir),
        "theme": str(theme.get("name", "custom")),
        "cache_key": manifest["cache_key"],
        "cache_hit": manifest["cache_hit"],
        "extract_elapsed_s": manifest["extract_elapsed_s"],
        "compose_elapsed_s": compose_elapsed,
        "total_elapsed_s": round(time.perf_counter() - t_total, 2),
        "pitot_rms_errors_pct": manifest["pitot_rms_errors_pct"],
        "ultrasonic_z45_errors_pct": manifest["ultrasonic_z45_errors_pct"],
        "swirl_angle_by_elevation": [
            {"origin": m["origin"], "angle_mean": m.get("angle_mean"), "angle_max": m.get("angle_max"), "angle_pct_le_15": m.get("angle_pct_le_15")}
            for m in manifest["slice_meta"]
        ],
        "figures": results,
        "batch_audit": [batch_aud["status"], batch_aud["batch_warnings"]],
    }
    board_path = generate_review_board_html(summary, qa_dir / "review_board.html")
    summary["review_board_html"] = str(board_path)
    (qa_dir / "suite_v2_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
