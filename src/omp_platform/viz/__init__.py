"""Publication-ready single & composite visualization templates, dual offline backends, and deterministic QC."""
from .audit import (
    audit_figure_manifest,
    audit_report_figure_hashes,
    check_colorbar_ticks,
    check_image_content,
    check_shared_colorbar_consistency,
    check_text_bbox_collisions,
    effective_dpi,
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

from .execute import (
    execute,
    figure_audit,
)
from .macros import (
    FigureSpec,
    Macro,
    MACROS,
    expand_macro,
    normalize_figure,
)
from .paraview_exec import (
    PVBatch,
    PVReceipt,
    execute_pvbatch,
    probe_pvpython,
)
from .vizspec import (
    ColorbarGroup,
    DifferenceRef,
    FieldData,
    FieldRef,
    GridSlot,
    Layout,
    Panel,
    ReferenceOverlay,
    RenderPlan,
    S7Policy,
    VizSpec,
    compile_viz,
    difference,
)

__all__ = [
    "effective_dpi",
    "execute",
    "figure_audit",
    "FigureSpec",
    "Macro",
    "MACROS",
    "expand_macro",
    "normalize_figure",
    "PVBatch",
    "PVReceipt",
    "execute_pvbatch",
    "probe_pvpython",
    "ColorbarGroup",
    "DifferenceRef",
    "FieldData",
    "FieldRef",
    "GridSlot",
    "Layout",
    "Panel",
    "ReferenceOverlay",
    "RenderPlan",
    "S7Policy",
    "VizSpec",
    "compile_viz",
    "difference",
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
