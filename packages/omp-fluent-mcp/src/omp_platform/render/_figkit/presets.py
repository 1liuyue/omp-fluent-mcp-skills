"""Journal presets (including Elsevier Measurement & Graphical Abstract) and CFD figure archetypes."""
from __future__ import annotations

from pathlib import Path
from typing import Any

MM_PER_INCH = 25.4

JOURNAL_PRESETS: dict[str, dict[str, Any]] = {
    "nature-1col": {"print_inches": [3.50, 2.65], "dpi": 600, "panel_label_style": "lower", "min_font_pt": 5.0},
    "nature-1.5col": {"print_inches": [4.72, 3.30], "dpi": 600, "panel_label_style": "lower", "min_font_pt": 5.0},
    "nature-2col": {"print_inches": [7.20, 4.20], "dpi": 600, "panel_label_style": "lower", "min_font_pt": 5.0},
    "science-1col": {"print_inches": [2.25, 2.00], "dpi": 600, "panel_label_style": "upper", "min_font_pt": 5.0},
    "science-1.5col": {"print_inches": [4.76, 3.20], "dpi": 600, "panel_label_style": "upper", "min_font_pt": 5.0},
    "science-2col": {"print_inches": [7.24, 4.20], "dpi": 600, "panel_label_style": "upper", "min_font_pt": 5.0},
    "elsevier-1col": {
        "print_inches": [3.54, 2.65],
        "dpi": 600,
        "panel_label_style": "paren_lower",
        "min_font_pt": 6.0,
        "max_height_mm": 240.0,
        "font_sans": ["Arial", "Helvetica", "DejaVu Sans"],
    },
    "elsevier-1.5col": {
        "print_inches": [5.51, 3.67],
        "dpi": 600,
        "panel_label_style": "paren_lower",
        "min_font_pt": 6.0,
        "max_height_mm": 240.0,
        "font_sans": ["Arial", "Helvetica", "DejaVu Sans"],
    },
    "elsevier-2col": {
        "print_inches": [7.48, 4.50],
        "dpi": 600,
        "panel_label_style": "paren_lower",
        "min_font_pt": 6.0,
        "max_height_mm": 240.0,
        "font_sans": ["Arial", "Helvetica", "DejaVu Sans"],
    },
    "elsevier-ga": {
        # Elsevier Graphical Abstract: >= 1328 x 531 px (~2.5:1), >= 300 DPI, legible at 500x200 TOC
        "print_inches": [5.00, 2.00],
        "dpi": 300,
        "panel_label_style": "paren_lower",
        "min_font_pt": 10.0,
        "max_height_mm": 240.0,
        "is_graphical_abstract": True,
        "font_sans": ["Arial", "Helvetica", "DejaVu Sans"],
    },
    "asme-1col": {"print_inches": [3.25, 2.50], "dpi": 600, "panel_label_style": "paren_lower", "min_font_pt": 6.0},
    "asme-2col": {"print_inches": [6.75, 4.10], "dpi": 600, "panel_label_style": "paren_lower", "min_font_pt": 6.0},
    "thesis-cn": {
        "print_inches": [5.71, 3.80],
        "dpi": 600,
        "panel_label_style": "paren_lower",
        "min_font_pt": 6.5,
        "font_sans": ["Microsoft YaHei", "SimHei", "Arial", "DejaVu Sans"],
    },
}

ARCHETYPES: dict[str, dict[str, Any]] = {
    "locator_matrix": {
        "description": "Left 3D translucent geometry locator + right MxN cross-section matrix + bottom shared discrete colorbar (Measurement Fig. 8/9).",
        "default_style": {
            "shared_colorbar": True,
            "colorbar_location": "bottom",
            "axis_mode": "framed_minimal",
        },
    },
    "hero_callout": {
        "description": "Asymmetric 3D hero panel linked via dashed cross-panel callout connectors to zoomed 2D/3D details and orthogonal slices (Measurement Fig. 1/3/7).",
        "default_style": {
            "shared_colorbar": True,
            "colorbar_location": "right",
        },
    },
    "scheme_matrix": {
        "description": "Multi-scheme comparison matrix reusing one CFD field with overlaid numbered probe/path geometries and dashed highlight box (Measurement Fig. 10/12).",
        "default_style": {
            "shared_colorbar": True,
            "colorbar_location": "bottom",
            "axis_mode": "framed_minimal",
        },
    },
    "parametric_row": {
        "description": "Compact 1xN parametric row comparing operating loads or Reynolds numbers with framed contours and shared bottom colorbar (Measurement Fig. 5/6).",
        "default_style": {
            "shared_colorbar": True,
            "colorbar_location": "bottom",
            "axis_mode": "framed_minimal",
        },
    },
    "gallery_3d": {
        "description": "Multi-variant 3D translucent gallery rendered from a single camera pose (Measurement Fig. 14).",
        "default_style": {
            "shared_colorbar": False,
            "axis_mode": "framed_minimal",
        },
    },
    "oblique_plane_paths": {
        "description": "2x2 oblique or acoustic-plane contour grid with chord path overlays and grouped colorbars (Measurement Fig. 16/17).",
        "default_style": {
            "shared_colorbar": True,
            "colorbar_location": "right",
        },
    },
    "validation_xy": {
        "description": "Single-column or 1x2 XY validation / mesh-independence curves with boxed inward ticks and GUM uncertainty bars (Measurement Fig. 2/4).",
        "default_style": {
            "axis_mode": "boxed",
            "redundant_encoding": True,
        },
    },
    "graphical_abstract": {
        "description": "Elsevier 2.5:1 wide landscape Graphical Abstract (>= 1328x531 px, >= 300 DPI, >= 10 pt text, no title).",
        "default_style": {
            "shared_colorbar": True,
            "colorbar_location": "bottom",
            "axis_mode": "framed_minimal",
        },
    },
}


def infer_category_from_panels(panels: list[dict[str, Any]]) -> str:
    """Auto-infer legacy A-F category from panel kinds when recipe omits 'category'."""
    kinds = {str(p.get("kind") or "") for p in panels}
    n = len(panels)
    if n == 1:
        return "B" if "curve" in kinds else "A"
    if kinds == {"curve"}:
        return "E"
    if "curve" in kinds and (kinds & {"visual", "image"}):
        return "D"
    return "C"


def export_captions_md(
    out_path: Path,
    *,
    stem: str,
    caption: str | None,
    panels: list[dict[str, Any]],
    journal_preset: str | None = None,
) -> Path:
    """Idempotently upsert an Elsevier-style separate captions Markdown entry by figure stem."""
    out_path = out_path.resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = "# Figure Captions (Separate Submission List)\n"
    error_defs: list[str] = []
    for p in panels:
        if p.get("kind") == "curve":
            for s in p.get("series") or []:
                ed = str(s.get("error_definition") or "").strip()
                if ed and ed not in error_defs:
                    error_defs.append(ed)
    body = (caption or f"Publication figure `{stem}`.").strip()
    if error_defs:
        body = f"{body} Uncertainty/error bars: {'; '.join(error_defs)}."
    preset_tag = f" *(preset: `{journal_preset}`)*" if journal_preset else ""
    new_line = f"- **{stem}**{preset_tag}: {body}\n"
    prefix = f"- **{stem}**"

    existing: list[str] = []
    if out_path.exists():
        existing = out_path.read_text(encoding="utf-8").splitlines(keepends=True)

    # Deduplicate any legacy repeated entries for the same stem while preserving order
    kept: list[str] = []
    replaced = False
    for line in existing:
        if line.startswith("#"):
            if not kept:
                kept.append(line if line.endswith("\n") else line + "\n")
            continue
        if line.startswith(prefix) and (len(line) == len(prefix) or line[len(prefix)] in (" ", ":", "*")):
            if not replaced:
                kept.append(new_line)
                replaced = True
            continue
        if line.strip():
            kept.append(line if line.endswith("\n") else line + "\n")

    if not kept or not kept[0].startswith("#"):
        kept.insert(0, header)
    if not replaced:
        kept.append(new_line)

    out_path.write_text("".join(kept), encoding="utf-8")
    return out_path
