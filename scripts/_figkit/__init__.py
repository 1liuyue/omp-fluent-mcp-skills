"""Modular building blocks for publication-grade CFD figure composition."""
from __future__ import annotations

from .annotations import (
    draw_annotation_layer,
    draw_callout_connectors,
    draw_highlight_boxes,
    draw_table_grid,
)
from .clabel_smart import place_smart_clabels
from .presets import (
    ARCHETYPES,
    JOURNAL_PRESETS,
    MM_PER_INCH,
    export_captions_md,
    infer_category_from_panels,
)
from .theme import (
    THEME_PRESETS,
    apply_theme_to_recipe,
    deep_merge,
    load_theme,
)

__all__ = [
    "ARCHETYPES",
    "JOURNAL_PRESETS",
    "MM_PER_INCH",
    "THEME_PRESETS",
    "apply_theme_to_recipe",
    "deep_merge",
    "draw_annotation_layer",
    "draw_callout_connectors",
    "draw_highlight_boxes",
    "draw_table_grid",
    "export_captions_md",
    "infer_category_from_panels",
    "load_theme",
    "place_smart_clabels",
]
