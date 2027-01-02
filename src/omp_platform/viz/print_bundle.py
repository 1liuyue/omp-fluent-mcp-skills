"""Print-quality, independently reproducible outputs for standalone VizSpec jobs."""

from __future__ import annotations

import csv
import json
from typing import Literal

import numpy as np
from PIL import Image

from ..store import sha256_file
from .field_display import plane_fields
from .planes import project
from . import publication as publication_checks
from .templates import publication_spec
from .vizspec import CHARTS, ColorbarGroup, Frozen


class PrintOptions(Frozen):
    preset: Literal["sci-double-col", "sci-single-col", "thesis-cn", "slide-16x9"] = "sci-double-col"
    width_mm: float | None = None
    font_size_pt: float | None = None
    font_en: str | None = None
    field_display: Literal["smooth", "cell"] = "smooth"
    language: Literal["zh", "en"] | None = None
    tiff: bool = False
    absolute_limit: float | None = None
    journal: Literal["jfm", "nature"] | None = None
    max_height_mm: float | None = None
    minimum_line_pt: float | None = None
    distribution_regions: tuple[str, ...] = ()
    purpose: Literal["field", "interpolation", "hotspots"] | None = None
    composition: Literal["preserve", "adaptive"] | None = None
    allow_split: bool = False


_ZH = {
    "Field": "物理场",
    "Velocity": "速度",
    "Profile": "剖面",
    "Residual": "残差",
    "Mesh": "网格",
    "Temperature": "温度",
    "Pressure": "压力",
    "Speed": "速度模",
    "VOF": "体积分数",
    "Density": "密度",
    "Baseline": "基准",
    "Candidate": "对比",
    "Delta": "差值",
    "Overview": "全局",
    "Hotspot": "局部极值",
    "Streamlines": "流线",
    "Locator": "截面位置",
    "Area mean": "面积平均",
    "Quality": "质量",
    "Boundary layer": "边界层",
    "Wall y plus": "壁面 y⁺",
    "Five bands": "五区间",
    "Point residual": "测点偏差",
    "Conservation": "守恒",
    "Regional temperature": "区域温度",
    "Relative error": "相对误差",
    "Metric vs h": "网格尺度对照",
    "Y plus": "壁面 y⁺",
}


def print_layout(spec, options, *, automatic=False, source_only=False):
    request = PrintOptions.model_validate(options)
    if request.purpose:
        from .composition import validate_question
        validate_question(spec, request.purpose)
    defaults = request.model_dump(include={"preset", "width_mm", "font_size_pt", "font_en", "field_display"})
    if request.journal == "nature":
        defaults.pop("font_size_pt")
    config = publication_spec(**defaults)
    config.update(request.model_dump(include={"journal", "max_height_mm", "minimum_line_pt", "absolute_limit"}, exclude_none=True))
    if any(config.get(k, 1.) <= 0 for k in ("max_height_mm", "minimum_line_pt")) or config.get("absolute_limit", 0.) < 0:
        raise ValueError("VIZ_INVALID_LIMIT")
    if request.journal == "nature":
        config["max_height_mm"] = min(config.get("max_height_mm", 170.), 170.)
        if request.width_mm is None:
            config["width_mm"] = 89 if request.preset == "sci-single-col" else 183
        if ((config["width_mm"] not in (89, 183) and not 120 <= config["width_mm"] <= 136)
                or request.font_size_pt is not None and not 5 <= request.font_size_pt <= 7):
            raise ValueError("VIZ_JOURNAL_SIZE")
        config["font_size_pt"] = request.font_size_pt if request.font_size_pt is not None else 7.
    if request.journal == "jfm":
        config["minimum_line_pt"] = max(.5, request.minimum_line_pt or .5)
    config["preset"] = request.preset
    if request.tiff:
        config["export"] = [*config["export"], "tiff"]
    chinese = (request.language or ("zh" if request.preset == "thesis-cn" else "en")) == "zh"
    layout = spec.layout
    width = config["width_mm"] * 72 / 25.4
    if source_only:
        # Analysis selectors use neutral internal boxes. Physical page layouts
        # are chosen only once the actual observations have been resolved.
        config.update(language="zh" if chinese else "en", panel_text_pt={}, panel_letters={},
                      allow_split=request.allow_split)
        return spec, config
    adaptive = request.composition == "adaptive" or (
        automatic and request.composition is None and request.preset != "slide-16x9")
    if adaptive:
        from .composition import arrange
        spec = arrange(spec, width, config, request)
        layout = spec.layout
    elif request.allow_split:
        raise ValueError("VIZ_ADAPTIVE_LAYOUT_REQUIRED")
    cols, rows = layout.cols, layout.rows
    height = (width*9/16 if request.preset == "slide-16x9" and not adaptive
              else width*layout.height_pt/layout.width_pt)
    if not config.get("rows_per_sheet") and height*25.4/72 > config.get("max_height_mm", float("inf"))+1e-8:
        raise ValueError("VIZ_HEIGHT_EXCEEDED: split panels or specify a shorter layout")
    layout = layout.model_copy(
        update={
            "rows": rows,
            "cols": cols,
            "width_pt": width,
            "height_pt": height,
            "dpi": config["dpi"],
            "font_pt": float(config["font_size_pt"]),
        }
    )
    panels = []
    groups = list(spec.colorbar_groups)
    for i, panel in enumerate(spec.panels):
        title = panel.title
        if panel.sources and panel.renderer_id not in CHARTS and panel.sources[0].kind == "field":
            ref = panel.sources[0]
            if automatic and title in ("Field", "Velocity", "Mesh"):
                title = {"vof": "VOF", "q_criterion": "Q-criterion", "yplus": "Wall y+"}.get(
                    ref.field_id, ref.field_id.replace("_", " ").capitalize()
                )
                if ref.component:
                    title += " " + ref.component
            if not panel.colorbar_group:
                group = ColorbarGroup(
                    group_id="scale-" + panel.panel_id,
                    unit=ref.unit,
                    colormap=config["colormap"],
                    requested_range=(0.0, 1.0) if ref.field_id == "vof" else None,
                )
                groups.append(group)
                panel = panel.model_copy(update={"colorbar_group": group.group_id})
        if chinese:
            title = _ZH.get(title, title.replace("Section ", "截面 ").replace("Branch ", "分支 "))
        if len(spec.panels) > 1 and request.journal != "nature":
            title = f"({chr(97 + i)}) {title}".strip()
        panels.append(panel.model_copy(update={"title": title}))
    if len(set(request.distribution_regions)) != len(request.distribution_regions) or len(request.distribution_regions) > 16:
        raise ValueError("VIZ_INVALID_REGIONS")
    config["distribution_regions"] = request.distribution_regions
    config["panel_letters"] = ({p.panel_id: chr(97+i) for i, p in enumerate(panels)}
                               if request.journal == "nature" and len(panels)>1 else {})
    config["panel_text_pt"] = {
        panel.panel_id: (panel.font_pt or layout.font_pt)*layout.scale_factor*panel.style.scale_factor
        for panel in panels}
    config["language"] = "zh" if chinese else "en"
    groups = [group.model_copy(update={"nice_bounds": True}) for group in groups]
    return spec.model_copy(
        update={"layout": layout, "panels": tuple(panels), "colorbar_groups": tuple(groups)}
    ), config


def reconstructions(plan, style, backend):
    """Resolve one physical smoothing scale per collection of compared panels."""
    if not style or backend:
        return {}, {}
    resolved, results, records, regional = {}, {}, {}, {}
    scales = {s.group_id: s for s in plan.scales}
    data = {item.panel_id: item.data for item in plan.fields}
    for panel, box in zip(plan.spec.panels, plan.boxes):
        field = data[panel.panel_id]
        if panel.style.display == "cell" or (panel.style.display is None and style.get("field_display") == "cell"):
            continue
        if panel.renderer_id != "cell_profile" and (panel.renderer_id != "contour_2d" or not box.group or scales[box.group].scale != "linear"):
            continue
        if field.association != "cell" or not field.continuous:
            continue
        if len(field.regions) > 1 and id(field) in regional:
            previous = regional[id(field)]
            records[panel.panel_id] = records[previous]
            if previous in results:
                results[panel.panel_id] = results[previous]
            continue
        q, _ = project(field.points_m, normal=field.normal)
        polys = [q[list(f)] for f in field.faces]
        if len(field.regions) > 1:
            from .regions import RegionalField
            regional[id(field)] = panel.panel_id
            chunks, ids, offset = [], [], 0
            for name, count in field.regions:
                end = offset + count
                chunks.append((polys[offset:end], field.values[offset:end]))
                ids.append(field.faces[offset:end])
                offset = end
            sub, receipt = plane_fields(chunks, dict(style, regional=True, field_display="smooth"),
                                        "m", point_ids=ids)
            valid = all(part.samples is not None for part in sub)
            if valid:
                results[panel.panel_id] = RegionalField(sub)
            records[panel.panel_id] = dict(method="regional_linear" if valid else "cell_constant",
                                          regions=receipt["panels"], partitions=field.regions)
            continue
        resolved.setdefault(box.group or panel.panel_id, []).append((panel.panel_id, polys, field))
    for group in resolved.values():
        # A map, a zoom and a profile on identical support use one reconstruction.
        unique = {}
        for pid, polys, field in group:
            unique.setdefault(id(field), (polys, field))
        fields, receipt = plane_fields(
            [(polys, f.values) for polys, f in unique.values()], dict(style, field_display="smooth"),
            "m", point_ids=[f.faces for _, f in unique.values()]
        )
        by_key = dict(zip(unique, zip(fields, receipt["panels"])))
        for pid, _, data_field in group:
            field, detail = by_key[id(data_field)]
            if field.samples is not None:
                results[pid] = field
            records[pid] = detail
    return results, records


def _deuteranopia_preview(image):
    """Approximate review at thumbnail size in linear sRGB, never applied to the print image."""
    # Machado et al. (2009), deuteranomaly severity 100. Coefficients cross-checked against
    # https://github.com/njsmith/colorspacious/blob/master/colorspacious/cvd.py
    matrix = np.array(
        [[0.367322, 0.860646, -0.227968], [0.280085, 0.672501, 0.047413], [-0.011820, 0.042940, 0.968881]],
        dtype=np.float32,
    )
    preview = image.copy()
    preview.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    rgb = np.asarray(preview.convert("RGB"), dtype=np.float32) / 255
    linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    simulated = np.clip(linear @ matrix.T, 0.0, 1.0)
    encoded = np.where(simulated <= 0.0031308, 12.92 * simulated, 1.055 * simulated ** (1 / 2.4) - 0.055)
    return Image.fromarray(np.rint(encoded * 255).astype(np.uint8))


def export_print(fig, png, style, *, bbox_inches=None):
    """Export the same artist tree with selectable labels. Never wrap a PNG in a PDF."""
    for ext in ("pdf", "svg"):
        if ext in style["export"]:
            fig.savefig(png.with_suffix("." + ext), format=ext, dpi=style["dpi"], bbox_inches=bbox_inches)
    with Image.open(png) as image:
        if "tiff" in style["export"]:
            image.convert("RGB").save(
                png.with_suffix(".tiff"), compression="tiff_lzw", dpi=(style["dpi"],) * 2
            )
        image.convert("L").save(png.with_name(png.stem + "-gray.png"), dpi=(style["dpi"],) * 2)
        _deuteranopia_preview(image).save(png.with_name(png.stem + "-deuteranopia.png"))
    result = publication_checks.inspect_print(png, style)
    result["visual_review"] = "pending"
    result["previews"] = ["grayscale", "deuteranopia_machado_2009"]
    if "tiff" in style["export"]:
        with Image.open(png.with_suffix(".tiff")) as tiff:
            tiff.load()
            if (
                list(tiff.size) != result["png_pixels"]
                or tiff.mode != "RGB"
                or any(abs(d - style["dpi"]) > 0.1 for d in tiff.info["dpi"])
            ):
                raise ValueError("VIZ_TIFF_INVALID")
    return result


def describe(plan, stage, key, entry, doc, inputs, measurements):
    """Bind reusable input, original quantitative data and captions to the same portable receipt."""
    from .measurements import VERSION, definitions, write_evidence
    specs = definitions(plan)
    for spec in specs:
        marks = measurements["layers"].get(spec["panel_id"], {})
        if "line_peak" in marks:
            spec["distinct_peak"] = bool(marks["line_peak"]["marked"])
    from .distributions import draw_distributions
    stats = []
    statistics_style = measurements.pop("_statistics_style", {})
    if statistics_style.get("distribution_regions"):
        from .mpl_helpers import print_style
        with print_style(statistics_style["preset"], statistics_style) as resolved:
            stats = draw_distributions(plan, stage, key, resolved)
    entry["measurement_version"] = VERSION
    extras = {}
    for ext in ("pdf", "svg", "tiff"):
        path = stage / f"{key}.{ext}"
        if path.exists():
            entry[ext + "_rel_path"], entry[ext + "_sha256"] = path.name, sha256_file(path)
    recipe = stage / f"{key}.recipe.json"
    records = inputs.records if inputs else []
    recipe.write_text(
        json.dumps(
            {
                "measurement_version": VERSION,
                "distributions": stats,
                "sheet_formats": measurements.get("print_qc", {}).get("formats", []),
                "sheets": [p["panel_ids"] for p in measurements.get("sheets", [])],
                "measurement_definitions": specs,
                "figure_id": key,
                "request": doc,
                "sources": records,
                "views": measurements.get("views", {}),
                "backend": measurements["backend"],
                "field_display": measurements.get("field_display", {}),
                "plan_sha256": plan.plan_sha256,
                "scales": [s.model_dump() for s in plan.scales],
            },
            allow_nan=False,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf8",
    )
    entry.update(recipe_rel_path=recipe.name, recipe_sha256=sha256_file(recipe))
    with (stage / f"{key}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        rows = csv.writer(handle)
        rows.writerow(
            [
                "panel",
                "series",
                "index",
                "association",
                "x",
                "y",
                "z",
                "x_unit",
                "value",
                "unit",
                "u",
                "v",
                "w",
                "segment_start", "region", "source_index_0based", "area_m2",
            ]
        )
        from .diagnostics import centroids
        geometry = {}
        for i, f in enumerate(plan.fields):
            d = f.data
            if id(d) not in geometry and d.association == "cell" and d.points_m and len(d.points_m[0]) == 2 and min(map(len, d.faces)) >= 3:
                points = np.asarray(d.points_m)
                geometry[id(d)] = centroids([points[list(face)] for face in d.faces])
            regions = (name for name, count in d.regions for _ in range(count))
            for j, v in enumerate(d.values):
                xyz = []
                area = ""
                if id(d) in geometry:
                    centers, areas = geometry[id(d)]
                    xyz = centers[j].tolist()
                    area = areas[j]
                elif d.points_m:
                    if d.association == "cell":
                        xyz = np.mean([d.points_m[k] for k in d.faces[j]], axis=0).tolist()
                    else:
                        xyz = list(d.points_m[j])
                vector = d.vectors[j] if d.vectors else ()
                rows.writerow(
                    [
                        f.panel_id,
                        i,
                        j,
                        d.association,
                        *xyz,
                        *([""] * (3 - len(xyz))),
                        d.x_unit,
                        v,
                        d.unit,
                        *vector,
                        *([""] * (3 - len(vector))),
                        int(j == 0 or j in d.breaks), next(regions, ""),
                        d.source_indices[j] if d.source_indices else "", area,
                    ]
                )
    for pid, rows in measurements.get("profiles", {}).items():
        index = [p.panel_id for p in plan.spec.panels].index(pid)
        with (stage / f"{key}.profile-{index}.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
            writer.writeheader()
            writer.writerows(rows)
    diagnostics = dict(profiles=measurements.get("profiles", {}), views=measurements.get("views", {}),
                       layers=measurements.get("layers", {}), display=measurements.get("field_display", {}),
                       print_qc=measurements.get("print_qc", {}))
    write_evidence(plan, stage, key, diagnostics, specs)
    (stage / f"{key}.diagnostics.json").write_text(json.dumps(diagnostics, ensure_ascii=False, allow_nan=False,
                                                       indent=2), encoding="utf8")
    for path in stage.iterdir():
        if path.name not in [entry.get(k + "_rel_path") for k in ("image", "pdf", "svg", "tiff", "recipe")]:
            extras[path.name] = sha256_file(path)
    entry["supplement_sha256"] = extras
