"""Classic macros, with ordered inputs documented by the panel roles below."""
from __future__ import annotations

from types import MappingProxyType

from .templates import COMPOSITE_TEMPLATES, SINGLE_FIGURE_TYPES
from .vizspec import (ColorbarGroup, DifferenceRef, FieldRef, Frozen, GridSlot, Layout,
                      Panel, ReferenceOverlay, VizSpec)

# role, renderer. Each role consumes a distinct source except derived delta/zoom.
_SINGLE = {
    "contour_2d": ("field", "contour_2d"),
    "vector_quiver": ("velocity", "vector_quiver"),
    "streamline_3d": ("streamlines", "streamline_3d"),
    "residual_monitor": ("residual", "convergence_curve"),
    "xy_profile": ("profile", "xy_profile"),
    "mesh_slice": ("mesh", "mesh_slice"),
    "yplus_histogram": ("y_plus", "histogram"),
}
_COMPOSITE = {
    "geometry_locator_sections": (("locator", "locator_3d"),
                                  *((f"section_{i}", "contour_2d") for i in range(1, 5)),
                                  ("area_mean", "xy_profile")),
    "multi_branch_shared_colorbar": tuple((f"branch_{i}", "contour_2d") for i in range(1, 4)),
    "branch_difference_map": (("baseline", "contour_2d"), ("candidate", "contour_2d"),
                              ("delta", "contour_2d")),
    "mesh_and_quality_panel": (("overview", "mesh_slice"), ("boundary_layer", "mesh_slice"),
                               ("quality", "histogram")),
    "convergence_dashboard": (("residual", "convergence_curve"), ("regional_temperature", "xy_profile"),
                              ("conservation", "bar_comparison")),
    "gci_grid_independence": (("metric_vs_h", "xy_profile"), ("relative_error", "bar_comparison")),
    "validation_vs_experiment": (("profile", "xy_profile"), ("point_residual", "xy_profile")),
    "boundary_layer_yplus_panel": (("wall_y_plus", "contour_2d"), ("five_bands", "bar_comparison")),
    "hotspot_inset_closeup": (("overview", "contour_2d"), ("hotspot", "contour_2d")),
}
if (len(_SINGLE) != 7 or len(_COMPOSITE) != 9 or set(_SINGLE) & set(_COMPOSITE)
        or set(_SINGLE) != set(SINGLE_FIGURE_TYPES) or set(_COMPOSITE) != set(COMPOSITE_TEMPLATES)
        or any(len(roles) != COMPOSITE_TEMPLATES[name].panels for name, roles in _COMPOSITE.items())):
    raise RuntimeError("VIZ_MACRO_REGISTRY_DRIFT")
MACROS = MappingProxyType({**{k: (v,) for k, v in _SINGLE.items()}, **_COMPOSITE})


class Macro(Frozen):
    macro: str
    sources: tuple[FieldRef, ...]
    layout: Layout | None = None
    reference_overlays: tuple[ReferenceOverlay, ...] = ()


FigureSpec = Macro | VizSpec


def expand_macro(name: str, **args) -> VizSpec:
    if name not in MACROS:
        raise ValueError("VIZ_UNKNOWN_MACRO")
    try:
        call = Macro(macro=name, **args)
    except ValueError as exc:
        raise ValueError("VIZ_MACRO_ARGS") from exc
    if call.layout and min(call.layout.rows, call.layout.cols) < 1:
        raise ValueError("VIZ_LAYOUT_INVALID")
    roles = MACROS[name]
    refs = list(call.sources)
    derived = name in {"branch_difference_map", "hotspot_inset_closeup"}
    if len(refs) != len(roles)-int(derived):
        raise ValueError("VIZ_MACRO_ARGS")
    if name == "validation_vs_experiment" and not any(
            o.panel_id == "profile" and o.style == "errorbar" for o in call.reference_overlays):
        raise ValueError("VIZ_MACRO_ARGS")
    shared = set()
    if name == "branch_difference_map":
        refs.append(DifferenceRef(lhs=refs[1], rhs=refs[0]))
        shared = {0, 1}
    elif name == "hotspot_inset_closeup":
        refs.append(refs[0])
        shared = {0, 1}
    elif name == "geometry_locator_sections":
        shared = {1, 2, 3, 4}
    elif name == "multi_branch_shared_colorbar":
        shared = {0, 1, 2}
    cols = min(3, len(roles))
    rows = len(roles)//cols
    layout = call.layout or Layout(rows=rows, cols=cols, width_pt=228*cols, height_pt=192*rows)
    groups = ()
    if shared:
        groups = (ColorbarGroup(group_id="shared", unit=refs[min(shared)].unit, colormap="viridis"),)
    panels = tuple(Panel(panel_id=role, renderer_id=renderer, sources=(refs[i],),
                         slot=GridSlot(row=i//layout.cols, col=i%layout.cols),
                         colorbar_group="shared" if i in shared else None,
                         title=role.replace("_", " ").capitalize(),
                         style={"zoom": "maximum"} if role == "hotspot" else {})
                   for i, (role, renderer) in enumerate(roles))
    return VizSpec(layout=layout, panels=panels, colorbar_groups=groups,
                   reference_overlays=call.reference_overlays)


def normalize_figure(figure: FigureSpec | dict) -> VizSpec:
    if isinstance(figure, Macro):
        figure = figure.model_dump()
    if isinstance(figure, dict) and "macro" in figure:
        args = dict(figure)
        return expand_macro(args.pop("macro"), **args)
    return VizSpec.model_validate(figure.model_dump() if isinstance(figure, VizSpec) else figure)
