"""4-Pass journal publication figure audit CLI (typography, raster DPI/TIFF, accessibility).

Audits rendered PDF, PNG, JPEG, or TIFF publication figures against journal
column-width, font-embedding (rejecting Type 3), minimum font point size,
effective DPI, RGB LZW-TIFF hygiene, and monochrome/colorblind contrast rules.
A clean result is ``EVIDENCE-COMPLETE``. That status is not a figure-gate ``PASS``.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any

PT_PER_INCH = 72.0
MM_PER_INCH = 25.4

PUBLISHER_SPECS: dict[str, dict[str, Any]] = {
    "nature": {"1col_mm": 89.0, "1.5col_mm": 120.0, "2col_mm": 183.0, "max_height_mm": 247.0, "min_font_pt": 5.0},
    "science": {"1col_mm": 57.0, "1.5col_mm": 121.0, "2col_mm": 184.0, "max_height_mm": 233.0, "min_font_pt": 5.0},
    "elsevier": {"1col_mm": 90.0, "1.5col_mm": 140.0, "2col_mm": 190.0, "max_height_mm": 240.0, "min_font_pt": 6.0},
    "asme": {"1col_mm": 82.6, "2col_mm": 171.5, "max_height_mm": 229.0, "min_font_pt": 6.0},
    "thesis-cn": {"1col_mm": 145.0, "2col_mm": 145.0, "max_height_mm": 210.0, "min_font_pt": 6.5},
}

ARTWORK_DPI_FLOORS: dict[str, float] = {
    "halftone": 300.0,
    "combination": 500.0,
    "lineart": 1000.0,
}

_RE_ANGLE_ZERO_TYPO = re.compile(r"(?:angle|deg(?:ree)?s?)\s*[\(\[]\s*0\s*[\)\]]", re.IGNORECASE)
_RE_SI_MISSING_SPACE = re.compile(r"(?<![A-Za-z_])(?:\d+(?:\.\d+)?)(?:m/s|°C|kPa\b|MPa\b|Pa\b|mm\b|cm\b|km\b|m\b|K\b)")
_RE_UNIT_PAREN = re.compile(r"\(\s*(?:m/s|m\s*s\^-1|m·s⁻¹|Pa|kPa|MPa|K|°C|°|deg|%|m|mm|s|kg/s)\s*\)")
_RE_UNIT_BRACKET = re.compile(r"\[\s*(?:m/s|m\s*s\^-1|m·s⁻¹|Pa|kPa|MPa|K|°C|°|deg|%|m|mm|s|kg/s)\s*\]")
_RE_LABEL_PAREN = re.compile(r"^\([a-z]\)$")
_RE_LABEL_HALF = re.compile(r"^[a-z]\)$")


def _detect_rainbow_colormap(rgb: np.ndarray) -> bool:
    """Heuristic check for full-hue-sweep Jet/Rainbow colormaps on saturated ink pixels."""
    import numpy as np

    arr = rgb.astype(np.float32) / 255.0
    cmax = arr.max(axis=2)
    cmin = arr.min(axis=2)
    delta = cmax - cmin
    sat = np.where(cmax > 1e-6, delta / np.maximum(cmax, 1e-6), 0.0)
    mask = (sat > 0.55) & (cmax > 0.35)
    n_sat = int(mask.sum())
    if n_sat < 400:
        return False
    r, g, b = arr[..., 0][mask], arr[..., 1][mask], arr[..., 2][mask]
    cm, dm = cmax[mask], delta[mask]
    hue = np.zeros_like(cm)
    r_m = cm == r
    g_m = (~r_m) & (cm == g)
    b_m = (~r_m) & (~g_m)
    hue[r_m] = 60.0 * (((g[r_m] - b[r_m]) / dm[r_m]) % 6.0)
    hue[g_m] = 60.0 * (((b[g_m] - r[g_m]) / dm[g_m]) + 2.0)
    hue[b_m] = 60.0 * (((r[b_m] - g[b_m]) / dm[b_m]) + 4.0)
    hue = np.mod(hue, 360.0)
    # Jet/Rainbow populates red, yellow, green, cyan, and blue simultaneously
    bins = [
        ((hue < 30.0) | (hue >= 330.0)).mean(),   # red
        ((hue >= 35.0) & (hue < 80.0)).mean(),    # yellow
        ((hue >= 85.0) & (hue < 155.0)).mean(),   # green
        ((hue >= 160.0) & (hue < 210.0)).mean(),  # cyan
        ((hue >= 210.0) & (hue < 265.0)).mean(),  # blue
    ]
    return all(frac >= 0.015 for frac in bins)


def _lint_pdf_text_semantics(texts: list[str], *, graphical_abstract: bool = False) -> tuple[dict[str, Any], list[str], list[str]]:
    """Detect unit/glyph typos (e.g. Angle (0)), SI spacing misses, mixed brackets, and panel-label drift."""
    issues: list[str] = []
    warnings: list[str] = []
    joined = "\n".join(texts)
    typos = _RE_ANGLE_ZERO_TYPO.findall(joined)
    if typos:
        issues.append("unit_glyph_typo_detected")
    si_misses = _RE_SI_MISSING_SPACE.findall(joined)
    if si_misses:
        warnings.append("si_unit_missing_space")
    has_paren_units = bool(_RE_UNIT_PAREN.search(joined))
    has_bracket_units = bool(_RE_UNIT_BRACKET.search(joined))
    if has_paren_units and has_bracket_units:
        warnings.append("mixed_unit_brackets")
    paren_labels = [t for t in texts if _RE_LABEL_PAREN.match(t.strip())]
    half_labels = [t for t in texts if _RE_LABEL_HALF.match(t.strip())]
    if paren_labels and half_labels:
        warnings.append("inconsistent_panel_labels")
    if graphical_abstract and "graphical abstract" in joined.lower():
        issues.append("graphical_abstract_contains_forbidden_heading")
    return (
        {
            "angle_zero_typos": typos[:5],
            "si_missing_space_examples": si_misses[:5],
            "unit_bracket_style": (
                "mixed" if (has_paren_units and has_bracket_units)
                else ("paren" if has_paren_units else ("bracket" if has_bracket_units else None))
            ),
            "panel_label_style": (
                "mixed" if (paren_labels and half_labels)
                else ("paren_lower" if paren_labels else ("half_paren_lower" if half_labels else None))
            ),
        },
        issues,
        warnings,
    )


def _srgb_to_linear(rgb: np.ndarray) -> np.ndarray:
    import numpy as np

    arr = np.clip(rgb.astype(np.float32) / 255.0, 0.0, 1.0)
    return np.where(arr <= 0.04045, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(lin: np.ndarray) -> np.ndarray:
    import numpy as np

    lin = np.clip(lin, 0.0, 1.0)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * (lin ** (1.0 / 2.4)) - 0.055)
    return np.clip(np.rint(srgb * 255.0), 0, 255).astype(np.uint8)


# Machado, Oliveira, and Fernandes (2009) physiologically-based dichromacy
# matrices on linearized sRGB (exact D65 whitepoint preservation: row sums = 1).
_SIM_DEUTERANOPIA = (
    (0.367322, 0.860646, -0.227968),
    (0.280085, 0.672501, 0.047413),
    (-0.011820, 0.042940, 0.968881),
)
_SIM_PROTANOPIA = (
    (0.152286, 1.052583, -0.204868),
    (0.114503, 0.786281, 0.099216),
    (-0.003882, -0.048116, 1.051998),
)


def simulate_cvd(rgb: np.ndarray, mode: str) -> np.ndarray:
    """Apply Machado et al. (2009) linearized sRGB dichromacy simulation."""
    import numpy as np

    lin = _srgb_to_linear(rgb)
    mat = np.asarray(_SIM_DEUTERANOPIA if mode == "deuteranopia" else _SIM_PROTANOPIA, dtype=np.float32)
    sim_lin = lin @ mat.T
    return _linear_to_srgb(sim_lin)


def _extract_detail_crops(
    rgb: np.ndarray,
    crops_dir: Path,
    crop_grid: tuple[int, int] | None = None,
) -> list[str]:
    """Export native-resolution overlapping grid crops so detail inspection is never thumbnail-only."""
    from PIL import Image

    h, w = rgb.shape[:2]
    rows, cols = crop_grid if crop_grid else ((1, 3) if (w / max(h, 1)) > 1.8 else (2, 2))
    rows, cols = max(1, int(rows)), max(1, int(cols))
    crops_dir = crops_dir.resolve()
    crops_dir.mkdir(parents=True, exist_ok=True)
    pad_x = max(8, int(round(0.06 * w / cols)))
    pad_y = max(8, int(round(0.06 * h / rows)))
    written: list[str] = []
    for r in range(rows):
        y0 = max(0, int(round(r * h / rows)) - pad_y)
        y1 = min(h, int(round((r + 1) * h / rows)) + pad_y)
        for c in range(cols):
            x0 = max(0, int(round(c * w / cols)) - pad_x)
            x1 = min(w, int(round((c + 1) * w / cols)) + pad_x)
            out_path = crops_dir / f"crop_r{r}_c{c}.png"
            Image.fromarray(rgb[y0:y1, x0:x1], mode="RGB").save(out_path, format="PNG")
            written.append(str(out_path))
    return written


def _accessibility_audit(
    rgb: np.ndarray,
    preview_out: Path | None,
    *,
    min_ink_fraction: float = 0.10,
) -> tuple[dict[str, Any], list[str], str | None]:
    import numpy as np

    warnings: list[str] = []
    lin = _srgb_to_linear(rgb)
    lum = 0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]
    ink_mask = lum < 0.97
    if np.any(ink_mask):
        ink_lum = lum[ink_mask]
        p05, p95 = float(np.percentile(ink_lum, 5)), float(np.percentile(ink_lum, 95))
        dyn = round(p95 - p05, 4)
        ink_fraction = round(float(ink_mask.mean()), 4)
    else:
        p05 = p95 = dyn = 0.0
        ink_fraction = 0.0
    if ink_fraction < float(min_ink_fraction):
        warnings.append("excessive_whitespace_sparse_canvas")
    if ink_fraction > 0.92:
        warnings.append("overcrowded_canvas_low_whitespace")
    # Regional tile whitespace check (catches a single dead/empty panel masked by global average)
    th, tw = ink_mask.shape
    tile_inks: list[float] = []
    if th >= 40 and tw >= 40:
        for r0 in (0, th // 2):
            for c0 in (0, tw // 2):
                tile_inks.append(float(ink_mask[r0 : r0 + th // 2, c0 : c0 + tw // 2].mean()))
    min_tile_ink = round(min(tile_inks), 4) if tile_inks else ink_fraction
    if min_tile_ink < 0.04 and ink_fraction >= float(min_ink_fraction):
        warnings.append("regional_dead_whitespace_panel")
    if dyn < 0.15:
        warnings.append("low_grayscale_contrast")
    rainbow_suspected = _detect_rainbow_colormap(rgb)
    if rainbow_suspected:
        warnings.append("rainbow_colormap_suspected")

    gray_srgb = _linear_to_srgb(np.repeat(lum[..., None], 3, axis=2))
    deut = simulate_cvd(rgb, "deuteranopia")

    preview_path_str: str | None = None
    if preview_out is not None:
        from PIL import Image, ImageDraw

        preview_out = preview_out.resolve()
        preview_out.parent.mkdir(parents=True, exist_ok=True)
        h, w = rgb.shape[:2]
        banner_h = 34
        gap = 8
        canvas = Image.new("RGB", (w * 3 + gap * 2, h + banner_h), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        panels = [
            ("Original", Image.fromarray(rgb, mode="RGB")),
            ("Grayscale (BT.709 Print)", Image.fromarray(gray_srgb, mode="RGB")),
            ("Deuteranopia (CVD Sim)", Image.fromarray(deut, mode="RGB")),
        ]
        for idx, (label, panel_img) in enumerate(panels):
            x0 = idx * (w + gap)
            canvas.paste(panel_img, (x0, banner_h))
            draw.rectangle([x0, banner_h, x0 + w - 1, banner_h + h - 1], outline=(200, 205, 210), width=1)
            draw.text((x0 + 10, 10), label, fill=(20, 24, 31))
        canvas.save(preview_out, format="PNG")
        preview_path_str = str(preview_out)

    return (
        {
            "ink_fraction": ink_fraction,
            "non_white_fraction": ink_fraction,
            "grayscale_ink_luminance_p05": round(p05, 4),
            "grayscale_ink_luminance_p95": round(p95, 4),
            "grayscale_dynamic_range": dyn,
            "rainbow_colormap_suspected": rainbow_suspected,
        },
        warnings,
        preview_path_str,
    )


def audit_figure(
    file_path: str | Path,
    *,
    publisher: str | None = None,
    column: str | None = None,
    print_inches: tuple[float, float] | None = None,
    dpi_floor: float = 600.0,
    artwork_type: str | None = None,
    graphical_abstract: bool = False,
    max_pdf_mb: float = 5.0,
    min_linewidth_pt: float = 0.5,
    min_ink_fraction: float = 0.10,
    preview_out: str | Path | None = None,
    toc_preview_out: str | Path | None = None,
    crops_dir: str | Path | None = None,
    crop_grid: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """Audit a PDF or raster figure file for journal publication compliance."""
    import numpy as np
    from PIL import Image, ImageDraw

    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Figure file does not exist: {path}")

    if artwork_type is not None:
        at_key = artwork_type.strip().lower()
        if at_key not in ARTWORK_DPI_FLOORS:
            raise ValueError(f"Unknown artwork_type {artwork_type!r}; expected {sorted(ARTWORK_DPI_FLOORS)}")
        dpi_floor = ARTWORK_DPI_FLOORS[at_key]
    elif graphical_abstract and dpi_floor > 300.0:
        dpi_floor = 300.0

    pub_spec = PUBLISHER_SPECS.get(publisher.lower()) if publisher else None
    if publisher and pub_spec is None:
        raise ValueError(f"Unknown publisher {publisher!r}; expected {sorted(PUBLISHER_SPECS)}")
    min_font_floor = 10.0 if graphical_abstract else (float(pub_spec["min_font_pt"]) if pub_spec else 5.0)

    issues: list[str] = []
    warnings: list[str] = []
    pdf_audit: dict[str, Any] | None = None
    raster_audit: dict[str, Any] | None = None
    semantic_lint: dict[str, Any] | None = None

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import fitz  # PyMuPDF

        with fitz.open(path) as doc:
            if len(doc) == 0:
                raise ValueError(f"Empty PDF: {path}")
            page = doc[0]
            rect = page.rect
            width_in = float(rect.width) / PT_PER_INCH
            height_in = float(rect.height) / PT_PER_INCH
            width_mm = width_in * MM_PER_INCH
            height_mm = height_in * MM_PER_INCH

            raw_fonts = page.get_fonts(full=True)
            font_records = [{"name": str(f[3]), "type": str(f[2])} for f in raw_fonts]
            type3_fonts = [r["name"] for r in font_records if "type3" in r["type"].lower()]
            if type3_fonts:
                issues.append("pdf_type3_font_detected")

            span_sizes: list[float] = []
            line_boxes: list[tuple[int, str, tuple[float, float, float, float]]] = []
            text_dict = page.get_text("dict")
            for b_idx, block in enumerate(text_dict.get("blocks", [])):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    l_texts: list[str] = []
                    lx0 = ly0 = float("inf")
                    lx1 = ly1 = float("-inf")
                    for span in line.get("spans", []):
                        st = str(span.get("text") or "").strip()
                        if st:
                            span_sizes.append(float(span["size"]))
                            l_texts.append(st)
                            sb = span.get("bbox")
                            if sb and len(sb) == 4:
                                lx0, ly0 = min(lx0, float(sb[0])), min(ly0, float(sb[1]))
                                lx1, ly1 = max(lx1, float(sb[2])), max(ly1, float(sb[3]))
                    if l_texts and lx1 > lx0 and ly1 > ly0:
                        line_boxes.append((b_idx, " ".join(l_texts)[:40], (lx0, ly0, lx1, ly1)))
            min_pt = round(min(span_sizes), 2) if span_sizes else None
            median_pt = round(float(np.median(span_sizes)), 2) if span_sizes else None
            if min_pt is not None and min_pt < min_font_floor - 0.15:
                issues.append("pdf_font_below_publisher_floor")
            elif min_pt is None:
                warnings.append("pdf_no_extractable_text_spans")

            text_overlaps: list[dict[str, str]] = []
            margin = 0.5
            for i in range(len(line_boxes)):
                ba, ta, (ax0, ay0, ax1, ay1) = line_boxes[i]
                for j in range(i + 1, len(line_boxes)):
                    bb, tb, (bx0, by0, bx1, by1) = line_boxes[j]
                    if ba == bb:
                        continue
                    iw = min(ax1 - margin, bx1 - margin) - max(ax0 + margin, bx0 + margin)
                    ih = min(ay1 - margin, by1 - margin) - max(ay0 + margin, by0 + margin)
                    if iw > 0.0 and ih > 0.0 and (iw * ih) >= 2.0:
                        text_overlaps.append({"a": ta, "b": tb})
                        if len(text_overlaps) >= 10:
                            break
                if len(text_overlaps) >= 10:
                    break
            if text_overlaps:
                issues.append("pdf_text_bbox_overlap_detected")

            stroke_widths = [
                float(d["width"])
                for d in page.get_drawings()
                if d.get("color") is not None and d.get("width") is not None and float(d["width"]) > 0.0
            ]
            min_lw = round(min(stroke_widths), 3) if stroke_widths else None
            hairline_count = sum(1 for w in stroke_widths if w < min_linewidth_pt - 0.02)
            if hairline_count > 0:
                issues.append("pdf_hairline_below_0_5pt")

            file_size_mb = round(path.stat().st_size / (1024.0 * 1024.0), 4)
            if file_size_mb > float(max_pdf_mb):
                issues.append("pdf_exceeds_size_limit_consider_rasterize_contours")

            target_mm = None
            if pub_spec and column:
                col_key = f"{column}_mm"
                if col_key not in pub_spec:
                    raise ValueError(f"Column {column!r} invalid for publisher {publisher!r}")
                target_mm = float(pub_spec[col_key])
                if abs(width_mm - target_mm) > 3.5:
                    warnings.append("pdf_width_differs_from_column_spec")
            if pub_spec and pub_spec.get("max_height_mm") is not None:
                if height_mm > float(pub_spec["max_height_mm"]) + 1.0:
                    issues.append("pdf_height_exceeds_publisher_max")

            line_texts = [tb for _, tb, _ in line_boxes]
            semantic_lint, sem_issues, sem_warnings = _lint_pdf_text_semantics(
                line_texts, graphical_abstract=graphical_abstract
            )
            issues.extend(sem_issues)
            warnings.extend(sem_warnings)

            pix = page.get_pixmap(dpi=200, alpha=False)
            rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
            native_rgb: np.ndarray | None = None
            if crops_dir is not None:
                pix_native = page.get_pixmap(dpi=max(int(round(dpi_floor)), 300), alpha=False)
                native_rgb = np.frombuffer(pix_native.samples, dtype=np.uint8).reshape(
                    pix_native.height, pix_native.width, 3
                ).copy()
            pdf_audit = {
                "page_count": len(doc),
                "file_size_mb": file_size_mb,
                "max_pdf_mb": float(max_pdf_mb),
                "width_mm": round(width_mm, 2),
                "height_mm": round(height_mm, 2),
                "max_height_mm": pub_spec.get("max_height_mm") if pub_spec else None,
                "width_inches": round(width_in, 4),
                "height_inches": round(height_in, 4),
                "target_column_mm": target_mm,
                "font_count": len(font_records),
                "fonts": font_records,
                "type3_fonts": type3_fonts,
                "text_span_count": len(span_sizes),
                "min_font_pt": min_pt,
                "median_font_pt": median_pt,
                "min_font_floor_pt": min_font_floor,
                "min_linewidth_pt": min_lw,
                "min_linewidth_floor_pt": float(min_linewidth_pt),
                "hairline_count": hairline_count,
                "text_overlaps": text_overlaps,
                "semantic_lint": semantic_lint,
            }
    elif suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
        with Image.open(path) as img:
            w, h = img.size
            mode = img.mode
            fmt = str(img.format or suffix.lstrip(".")).upper()
            compression = img.info.get("compression")
            embedded_dpi = img.info.get("dpi")
            emb_x = float(embedded_dpi[0]) if isinstance(embedded_dpi, (tuple, list)) and len(embedded_dpi) >= 2 else None
            emb_y = float(embedded_dpi[1]) if isinstance(embedded_dpi, (tuple, list)) and len(embedded_dpi) >= 2 else None
            if print_inches is not None:
                eff_x = w / float(print_inches[0])
                eff_y = h / float(print_inches[1])
            else:
                eff_x, eff_y = emb_x, emb_y
            if mode == "CMYK":
                issues.append("raster_cmyk_not_allowed_use_rgb")
            if suffix in {".tif", ".tiff"}:
                if "A" in mode:
                    issues.append("tiff_has_alpha_channel")
                if compression not in {"tiff_lzw", "tiff_adobe_deflate"}:
                    warnings.append("tiff_uncompressed")
            if graphical_abstract:
                if w < 1328 or h < 531:
                    issues.append("graphical_abstract_below_1328x531_min")
                ratio = w / max(h, 1)
                if not (1.8 <= ratio <= 3.2):
                    warnings.append("graphical_abstract_aspect_ratio_off_2_5")
            if eff_x is None or eff_y is None:
                warnings.append("raster_dpi_unknown")
            elif eff_x < dpi_floor - 1.0 or eff_y < dpi_floor - 1.0:
                issues.append("raster_dpi_below_floor")
            rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
            native_rgb = rgb
            raster_audit = {
                "format": fmt,
                "mode": mode,
                "pixels": [w, h],
                "compression": compression,
                "embedded_dpi": [round(emb_x, 2), round(emb_y, 2)] if emb_x and emb_y else None,
                "effective_dpi": [round(eff_x, 2), round(eff_y, 2)] if eff_x and eff_y else None,
                "dpi_floor": dpi_floor,
            }
    else:
        raise ValueError(f"Unsupported figure format {suffix!r}")

    prev_path = Path(preview_out) if preview_out else None
    acc_audit, acc_warnings, prev_str = _accessibility_audit(rgb, prev_path, min_ink_fraction=min_ink_fraction)
    detail_crops = (
        _extract_detail_crops(native_rgb if native_rgb is not None else rgb, Path(crops_dir), crop_grid)
        if crops_dir is not None
        else []
    )
    toc_preview_str: str | None = None
    if graphical_abstract and toc_preview_out is not None:
        toc_p = Path(toc_preview_out).resolve()
        toc_p.parent.mkdir(parents=True, exist_ok=True)
        src_im = Image.fromarray(native_rgb if native_rgb is not None else rgb, mode="RGB")
        src_im.thumbnail((500, 200), Image.Resampling.LANCZOS)
        src_im.save(toc_p, format="PNG")
        toc_preview_str = str(toc_p)

    for code in acc_warnings:
        if code == "excessive_whitespace_sparse_canvas":
            issues.append(code)
        elif code not in warnings:
            warnings.append(code)
    status = "FAIL" if issues else ("WARN" if warnings else "EVIDENCE-COMPLETE")
    return {
        "schema_version": 1,
        "tool": "scripts/journal_figure_audit.py",
        "file": str(path),
        "publisher": publisher,
        "column": column,
        "artwork_type": artwork_type,
        "graphical_abstract": graphical_abstract,
        "status": status,
        "issues": issues,
        "warnings": warnings,
        "pdf_audit": pdf_audit,
        "raster_audit": raster_audit,
        "accessibility_audit": acc_audit,
        "preview_image": prev_str,
        "toc_preview_image": toc_preview_str,
        "detail_crops": detail_crops,
    }


def audit_batch(
    batch_dir: str | Path,
    *,
    publisher: str | None = None,
    dpi_floor: float = 600.0,
    min_ink_fraction: float = 0.10,
) -> dict[str, Any]:
    """Audit all figures in a manuscript directory and check cross-figure consistency."""
    root = Path(batch_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Batch directory does not exist: {root}")
    candidates = sorted(
        p for p in root.iterdir()
        if p.is_file() and p.suffix.lower() in {".pdf", ".png", ".tif", ".tiff"}
        and not p.stem.endswith("_preview")
    )
    reports = [
        audit_figure(p, publisher=publisher, dpi_floor=dpi_floor, min_ink_fraction=min_ink_fraction)
        for p in candidates
    ]
    batch_warnings: list[str] = []
    font_sets: list[set[str]] = []
    label_styles: set[str] = set()
    bracket_styles: set[str] = set()
    for rep in reports:
        pa = rep.get("pdf_audit")
        if not pa:
            continue
        fams = {
            re.sub(r"^[A-Z]{6}\+", "", str(f.get("name") or "")).split("-")[0]
            for f in (pa.get("fonts") or [])
            if f.get("name")
        }
        if fams:
            font_sets.append(fams)
        sl = pa.get("semantic_lint") or {}
        if sl.get("panel_label_style"):
            label_styles.add(str(sl["panel_label_style"]))
        if sl.get("unit_bracket_style"):
            bracket_styles.add(str(sl["unit_bracket_style"]))
    if len(font_sets) >= 2 and not set.intersection(*font_sets):
        batch_warnings.append("batch_font_family_drift")
    if len(label_styles) > 1 or "mixed" in label_styles:
        batch_warnings.append("batch_panel_label_style_drift")
    if len(bracket_styles) > 1 or "mixed" in bracket_styles:
        batch_warnings.append("batch_unit_bracket_drift")
    any_fail = any(r["status"] == "FAIL" for r in reports)
    any_warn = any(r["status"] == "WARN" for r in reports) or bool(batch_warnings)
    return {
        "schema_version": 1,
        "tool": "scripts/journal_figure_audit.py",
        "mode": "batch",
        "batch_dir": str(root),
        "publisher": publisher,
        "figure_count": len(reports),
        "status": "FAIL" if any_fail else ("WARN" if any_warn else "EVIDENCE-COMPLETE"),
        "batch_warnings": batch_warnings,
        "figures": reports,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--file", help="PDF, PNG, JPEG, or TIFF figure path")
    group.add_argument("--batch-dir", help="Audit all figures in a directory for cross-figure manuscript consistency")
    parser.add_argument("--publisher", choices=sorted(PUBLISHER_SPECS), default=None)
    parser.add_argument("--column", choices=["1col", "1.5col", "2col"], default=None)
    parser.add_argument("--artwork-type", choices=sorted(ARTWORK_DPI_FLOORS), default=None, help="Elsevier 3-tier DPI floor: halftone (300), combination (500), lineart (1000)")
    parser.add_argument("--graphical-abstract", action="store_true", help="Enforce Elsevier Graphical Abstract (>=1328x531 px, >=300 DPI, no GA title)")
    parser.add_argument("--print-inches", nargs="+", type=float, default=None, help="Placed [width] or [width height] in inches")
    parser.add_argument("--dpi-floor", type=float, default=600.0)
    parser.add_argument("--max-pdf-mb", type=float, default=5.0)
    parser.add_argument("--min-linewidth-pt", type=float, default=0.5)
    parser.add_argument("--min-ink-fraction", type=float, default=0.10)
    parser.add_argument("--preview-out", default=None, help="Optional PNG output path for Original | Grayscale | Deuteranopia strip")
    parser.add_argument("--toc-preview-out", default=None, help="Optional 500x200 px ScienceDirect TOC preview path for Graphical Abstracts")
    parser.add_argument("--crops-dir", default=None, help="Optional directory to write native-resolution overlapping detail crops")
    parser.add_argument("--crop-grid", nargs=2, type=int, default=None, metavar=("ROWS", "COLS"), help="Optional crop grid rows cols")
    parser.add_argument("--out", default=None, help="Optional JSON report path")
    args = parser.parse_args(argv)

    if args.batch_dir:
        report = audit_batch(
            args.batch_dir,
            publisher=args.publisher,
            dpi_floor=args.dpi_floor,
            min_ink_fraction=args.min_ink_fraction,
        )
    else:
        print_dims: tuple[float, float] | None = None
        if args.print_inches is not None:
            if len(args.print_inches) == 1:
                w = float(args.print_inches[0])
                print_dims = (w, w * 0.7)
            elif len(args.print_inches) == 2:
                print_dims = (float(args.print_inches[0]), float(args.print_inches[1]))
            else:
                parser.error("--print-inches accepts 1 or 2 floats")

        report = audit_figure(
            args.file,
            publisher=args.publisher,
            column=args.column,
            print_inches=print_dims,
            dpi_floor=args.dpi_floor,
            artwork_type=args.artwork_type,
            graphical_abstract=args.graphical_abstract,
            max_pdf_mb=args.max_pdf_mb,
            min_linewidth_pt=args.min_linewidth_pt,
            min_ink_fraction=args.min_ink_fraction,
            preview_out=args.preview_out,
            toc_preview_out=args.toc_preview_out,
            crops_dir=args.crops_dir,
            crop_grid=tuple(int(x) for x in args.crop_grid) if args.crop_grid else None,
        )
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    return 1 if report["status"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
