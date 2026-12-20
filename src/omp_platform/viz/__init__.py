"""Publication-ready single & composite visualization templates, dual offline backends, and deterministic QC."""
from .audit import (
    audit_figure_manifest,
    check_image_content,
    check_shared_colorbar_consistency,
    check_text_bbox_collisions,
)
from .renderer import (
    build_paraview_batch_script,
    detect_render_backends,
    render_figure_contract,
)
from .templates import (
    COMPOSITE_TEMPLATES,
    FIGURE_PRESETS,
    SINGLE_FIGURE_TYPES,
)

__all__ = [
    "COMPOSITE_TEMPLATES",
    "FIGURE_PRESETS",
    "SINGLE_FIGURE_TYPES",
    "audit_figure_manifest",
    "build_paraview_batch_script",
    "check_image_content",
    "check_shared_colorbar_consistency",
    "check_text_bbox_collisions",
    "detect_render_backends",
    "render_figure_contract",
]
