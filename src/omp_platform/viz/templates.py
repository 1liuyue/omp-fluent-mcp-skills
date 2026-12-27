"""Universal single-figure types (7), composite layout templates (9), and customizable publication presets."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SINGLE_FIGURE_TYPES: tuple[str, ...] = (
    "contour_2d",
    "vector_quiver",
    "streamline_3d",
    "residual_monitor",
    "xy_profile",
    "mesh_slice",
    "yplus_histogram",
)


@dataclass(frozen=True)
class CompositeTemplate:
    template_id: str
    title: str
    panels: int
    shared_colorbar: bool
    layout_spec: str
    description: str


COMPOSITE_TEMPLATES: dict[str, CompositeTemplate] = {
    "geometry_locator_sections": CompositeTemplate(
        template_id="geometry_locator_sections",
        title="3D Geometry Locator + Multi-Section Contours + Area Mean",
        panels=6,
        shared_colorbar=True,
        layout_spec="3d-locator + 2x2-sections + shared-colorbar + area-mean-xy",
        description="Flow development at four stations with one speed scale and area means.",
    ),
    "multi_branch_shared_colorbar": CompositeTemplate(
        template_id="multi_branch_shared_colorbar",
        title="Section Comparison with Shared Colorbar",
        panels=3,
        shared_colorbar=True,
        layout_spec="three-sections + horizontal-shared-colorbar",
        description="Compare three interior stations of a single verified solution on an identical color scale.",
    ),
    "branch_difference_map": CompositeTemplate(
        template_id="branch_difference_map",
        title="Baseline vs Branch + Signed Difference Map",
        panels=3,
        shared_colorbar=False,
        layout_spec="baseline + candidate + diverging-delta-panel",
        description="Baseline and branch on shared sequential scale plus diverging delta field.",
    ),
    "mesh_and_quality_panel": CompositeTemplate(
        template_id="mesh_and_quality_panel",
        title="Domain Mesh Overview + Zoom Inset + Quality Distribution",
        panels=3,
        shared_colorbar=False,
        layout_spec="overview-mesh + bl-zoom-inset + quality-histogram",
        description="Demonstrates mesh topology, boundary-layer resolution, and orthogonal quality distribution.",
    ),
    "convergence_dashboard": CompositeTemplate(
        template_id="convergence_dashboard",
        title="Terminal residuals, regional temperatures and conservation",
        panels=3,
        shared_colorbar=False,
        layout_spec="residual ratios + volume averages + conservation ratios",
        description="Final diagnostics for a regional solution with explicit limits.",
    ),
    "gci_grid_independence": CompositeTemplate(
        template_id="gci_grid_independence",
        title="Coarse/Medium/Fine Grid Convergence & Richardson Extrapolation",
        panels=2,
        shared_colorbar=False,
        layout_spec="metric-vs-h + relative-error-bar",
        description="Displays grid refinement sequence, apparent order p, and GCI uncertainty band.",
    ),
    "validation_vs_experiment": CompositeTemplate(
        template_id="validation_vs_experiment",
        title="CFD Profile vs Experimental Measurements",
        panels=2,
        shared_colorbar=False,
        layout_spec="profile-overlay-with-errorbars + point-residual-plot",
        description="Quantitative comparison against reference/field data with error metrics.",
    ),
    "boundary_layer_yplus_panel": CompositeTemplate(
        template_id="boundary_layer_yplus_panel",
        title="Wall y+ Surface Map + Mutually Exclusive Band Distribution",
        panels=2,
        shared_colorbar=False,
        layout_spec="wall-yplus-contour + 5-band-bar",
        description="Pairs spatial wall y+ contours with the 5 mutually exclusive boundary-layer bands.",
    ),
    "hotspot_inset_closeup": CompositeTemplate(
        template_id="hotspot_inset_closeup",
        title="Full Field + Auto-Located 600-DPI Hotspot Inset",
        panels=2,
        shared_colorbar=True,
        layout_spec="main-contour + max-min-or-worst-cell-inset",
        description="Pairs main contour with high-DPI zoomed inset around numerical extrema or worst quality cells.",
    ),
}


FIGURE_PRESETS: dict[str, dict[str, Any]] = {
    "thesis-cn": {
        "width_mm": 160,
        "dpi": 600,
        "font_en": "Times New Roman",
        "font_zh": "SimSun",
        "font_size_pt": 9,
        "colormap": "viridis",
        "tick_direction": "in",
        "export": ["pdf", "png"],
        "colorbar_policy": {
            "uniform_linear_ticks": True,
            "uniform_decimals": True,
            "honest_log_labels": True,
            "zero_clipping": True,
        },
    },
    "sci-double-col": {
        "width_mm": 180,
        "dpi": 600,
        "font_en": "Arial",
        "font_zh": None,
        "font_size_pt": 8,
        "colormap": "viridis",
        "tick_direction": "in",
        "export": ["pdf", "svg", "png"],
        "colorbar_policy": {
            "uniform_linear_ticks": True,
            "uniform_decimals": True,
            "honest_log_labels": True,
            "zero_clipping": True,
        },
    },
    "sci-single-col": {
        "width_mm": 85,
        "dpi": 600,
        "font_en": "Arial",
        "font_zh": None,
        "font_size_pt": 8,
        "colormap": "cividis",
        "tick_direction": "in",
        "export": ["pdf", "png"],
        "colorbar_policy": {
            "uniform_linear_ticks": True,
            "uniform_decimals": True,
            "honest_log_labels": True,
            "zero_clipping": True,
        },
    },
    "slide-16x9": {
        "width_mm": 254,
        "dpi": 300,
        "font_en": "DejaVu Sans",
        "font_zh": "SimHei",
        "font_size_pt": 12,
        "colormap": "viridis",
        "tick_direction": "out",
        "export": ["pdf", "png"],
        "colorbar_policy": {
            "uniform_linear_ticks": True,
            "uniform_decimals": True,
            "honest_log_labels": True,
            "zero_clipping": True,
        },
    },
}


def publication_spec(preset: str, *, width_mm=None, font_size_pt=None, font_en=None,
                     field_display=None) -> dict[str, Any]:
    """Resolve print overrides without changing any shared preset."""
    if preset not in FIGURE_PRESETS:
        raise ValueError(f"Unsupported preset: {preset!r}")
    from ..tx.simulation_spec import FigureStyle

    style = FigureStyle(preset=preset, width_mm=width_mm, font_size_pt=font_size_pt, font_en=font_en,
                        field_display=field_display)
    return {**FIGURE_PRESETS[preset], **style.model_dump(exclude={'preset'}, exclude_none=True)}
