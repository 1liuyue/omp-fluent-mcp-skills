"""Global Theme Token system for consistent multi-figure publication suites.

Supports 3-level deep merge:
  built-in THEME_PRESETS -> suite-level theme dict/file -> individual figure recipe.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

THEME_PRESETS: dict[str, dict[str, Any]] = {
    "measurement-elsevier": {
        "name": "measurement-elsevier",
        "publisher": "elsevier",
        "journal_preset_2col": "elsevier-2col",
        "journal_preset_1_5col": "elsevier-1.5col",
        "journal_preset_1col": "elsevier-1col",
        "formats": ["pdf", "png", "tiff"],
        "camera_azimuth_deg": 62.0,
        "camera_elevation_deg": 12.0,
        "style": {
            "cmap": "viridis",
            "colorbar_location": "bottom",
            "colorbar_label_pos": "top",
            "colorbar_label_pad": 3.5,
            "colorbar_label_fontsize": 8.0,
            "colorbar_extend": "neither",
            "rasterize_contours": True,
        },
        "colors": {
            "accent_flow": "#0072B2",
            "accent_callout": "#C0392B",
            "ink": "#111827",
            "grid_inner": "#4B5563",
            "isoline": "#1F2937",
        },
        "typography": {
            "font_family": ["Arial", "Helvetica", "DejaVu Sans"],
            "min_font_pt": 6.0,
            "min_linewidth_pt": 0.52,
        },
    },
    "thesis-cn": {
        "name": "thesis-cn",
        "publisher": "elsevier",
        "journal_preset_2col": "thesis-cn",
        "journal_preset_1_5col": "thesis-cn",
        "journal_preset_1col": "thesis-cn",
        "formats": ["pdf", "png"],
        "camera_azimuth_deg": 62.0,
        "camera_elevation_deg": 12.0,
        "style": {
            "cmap": "viridis",
            "colorbar_location": "bottom",
            "colorbar_label_pos": "top",
            "colorbar_label_pad": 4.0,
            "colorbar_label_fontsize": 8.5,
            "colorbar_extend": "neither",
            "rasterize_contours": True,
        },
        "colors": {
            "accent_flow": "#0072B2",
            "accent_callout": "#C0392B",
            "ink": "#111827",
            "grid_inner": "#4B5563",
            "isoline": "#1F2937",
        },
        "typography": {
            "font_family": ["Microsoft YaHei", "SimHei", "Arial", "DejaVu Sans"],
            "min_font_pt": 6.5,
            "min_linewidth_pt": 0.55,
        },
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Non-destructive recursive dictionary merge (override wins)."""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_theme(theme_spec: str | Path | dict[str, Any] | None) -> dict[str, Any]:
    """Resolve a theme preset name, JSON file path, or inline dict."""
    if theme_spec is None:
        return copy.deepcopy(THEME_PRESETS["measurement-elsevier"])
    if isinstance(theme_spec, dict):
        base_name = str(theme_spec.get("extends") or theme_spec.get("name") or "measurement-elsevier")
        base = THEME_PRESETS.get(base_name, THEME_PRESETS["measurement-elsevier"])
        return deep_merge(base, theme_spec)
    key = str(theme_spec).strip()
    if key in THEME_PRESETS:
        return copy.deepcopy(THEME_PRESETS[key])
    path = Path(key)
    if path.is_file():
        raw = json.loads(path.read_text(encoding="utf-8"))
        return load_theme(raw)
    raise ValueError(f"Unknown theme preset or missing theme file: {theme_spec!r}")


def apply_theme_to_recipe(recipe: dict[str, Any], theme_spec: str | Path | dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge theme defaults into a figure recipe without clobbering explicit recipe overrides."""
    spec = theme_spec if theme_spec is not None else recipe.get("theme")
    if spec is None:
        return recipe
    theme = load_theme(spec)
    merged = copy.deepcopy(recipe)
    merged.setdefault("formats", list(theme.get("formats", ["pdf", "png"])))
    theme_style = theme.get("style") or {}
    merged["style"] = deep_merge(theme_style, merged.get("style") or {})
    if "journal_preset" not in merged:
        col_hint = str(merged.get("column_hint") or "2col").strip().lower()
        key = f"journal_preset_{col_hint.replace('.', '_')}"
        if key in theme:
            merged["journal_preset"] = theme[key]
    return merged
