"""Publication-ready single & composite visualization templates, dual offline backends, and deterministic QC."""
from .audit import (
    audit_figure_manifest,
    audit_report_figure_hashes,
    check_colorbar_ticks,
    check_image_content,
    check_shared_colorbar_consistency,
    check_text_bbox_collisions,
)
from .mpl_helpers import (
    apply_preset,
    collect_text_bboxes,
    nice_colorbar_bounds,
)
from .render_worker import execute_render_worker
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
    "audit_report_figure_hashes",
    "apply_preset",
    "build_paraview_batch_script",
    "check_colorbar_ticks",
    "check_image_content",
    "check_shared_colorbar_consistency",
    "check_text_bbox_collisions",
    "collect_text_bboxes",
    "detect_render_backends",
    "execute_render_worker",
    "nice_colorbar_bounds",
    "render_figure_contract",
]
