"""S7 compiler. A resolver maps a FieldRef to a FieldData or equivalent dict.

Points are in physical coordinates. Faces and paths contain zero-based point
indices. An explicit output_unit authorizes compatible difference conversion.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, field_validator, model_validator

Name = Annotated[str, Field(min_length=1, pattern=r"\S")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Positive = Annotated[StrictFloat, Field(gt=0)]
Renderer = Literal["scene_3d", "cell_profile", "contour_2d", "slice_3d", "iso_surface_3d", "streamline_3d", "streamtube_3d",
                   "vector_quiver", "xy_profile", "histogram", "mesh_slice",
                   "convergence_curve", "bar_comparison", "locator_3d"]
CHARTS = {"cell_profile", "xy_profile", "histogram", "convergence_curve", "bar_comparison"}
SEQUENTIAL = {"viridis", "cividis", "magma", "inferno", "plasma"}
DIVERGING = {"coolwarm", "RdBu_r", "PuOr", "vik", "broc"}


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Layout(Frozen):
    rows: StrictInt = 1
    cols: StrictInt = 1
    width_pt: Positive = 432
    height_pt: Positive = 288
    margins_pt: Annotated[StrictFloat, Field(ge=0)] = 12
    gap_pt: Annotated[StrictFloat, Field(ge=0)] = 12
    font_pt: Positive = 8
    dpi: Annotated[StrictInt, Field(gt=0)] = 600
    scale_factor: Positive = 1


class GridSlot(Frozen):
    row: StrictInt
    col: StrictInt
    rowspan: StrictInt = 1
    colspan: StrictInt = 1


class FieldRef(Frozen):
    kind: Literal["field"] = "field"
    run_id: Name
    observation_id: Name
    field_id: Name
    unit: str = ""
    component: str | None = None
    time_s: StrictFloat | None = None


class DifferenceRef(Frozen):
    kind: Literal["difference"] = "difference"
    lhs: FieldRef
    rhs: FieldRef
    alignment: Literal["exact", "mapped"] = "exact"
    output_unit: str | None = None


class ReferenceOverlay(Frozen):
    panel_id: Name
    label: Name
    x_unit: Name
    y_unit: Name
    x_values: tuple[StrictFloat, ...]
    y_values: tuple[StrictFloat, ...]
    y_err: tuple[StrictFloat, ...] | None = None
    source_sha256: Digest
    style: Literal["line", "markers", "band", "errorbar"]

    @field_validator("x_values", "y_values", "y_err", mode="wrap")
    @classmethod
    def valid_samples(cls, value, handler):
        try:
            return handler(value)
        except ValueError as exc:
            raise ValueError("VIZ_OVERLAY_INVALID") from exc

    @model_validator(mode="after")
    def check_errors(self):
        n = len(self.x_values)
        if (not n or len(self.y_values) != n
                or (self.y_err is None and self.style in {"errorbar", "band"})
                or (self.y_err is not None and (len(self.y_err) != n or min(self.y_err) < 0))):
            raise ValueError("VIZ_OVERLAY_INVALID")
        return self


class ColorbarGroup(Frozen):
    group_id: Name
    unit: str = ""
    colormap: Name
    scale: Literal["linear", "log", "symmetric"] = "linear"
    requested_range: tuple[StrictFloat, StrictFloat] | None = None
    nice_bounds: bool = False


class SpatialLayer(Frozen):
    renderer_id: Literal["slice_3d", "locator_3d", "iso_surface_3d", "streamline_3d", "streamtube_3d"]
    opacity: Annotated[StrictFloat, Field(gt=0, le=1)] = 1.


class PanelStyle(Frozen):
    layers_3d: tuple[SpatialLayer, ...] = ()
    camera: tuple[StrictFloat, StrictFloat] = (28., -65.)
    x_label: str | None = None
    y_label: str | None = None
    stride: Annotated[StrictInt, Field(ge=1)] = 1
    arrow_scale: Positive | None = None
    tube_radius_m: Positive | None = None
    scale_factor: Positive = 1
    window_m: tuple[StrictFloat, StrictFloat, StrictFloat, StrictFloat] | None = None
    profile_m: tuple[StrictFloat, StrictFloat, StrictFloat, StrictFloat] | None = None
    locator_m: tuple[StrictFloat, StrictFloat, StrictFloat, StrictFloat] | None = None
    display: Literal["smooth", "cell"] | None = None
    raw_title: str | None = None
    vectors: bool = False
    reference_speed: Positive | None = None
    spacing_pt: Positive = 17.
    mark_peak: bool = False
    threshold: StrictFloat | None = None
    isolines: tuple[StrictFloat, ...] = ()
    scale_bar_m: Positive | None = None
    categories: tuple[str, ...] = ()
    outline: tuple[tuple[tuple[StrictFloat, ...], ...], ...] | None = None

    @model_validator(mode="after")
    def validate_window(self):
        if len(self.isolines) > 12 or list(self.isolines) != sorted(set(self.isolines)):
            raise ValueError("VIZ_INVALID_ISOLINES")
        if self.profile_m and self.profile_m[:2] == self.profile_m[2:]:
            raise ValueError("VIZ_INVALID_PROFILE")
        if self.locator_m:
            a, b, c, d = self.locator_m
            if a >= b or c >= d:
                raise ValueError("VIZ_INVALID_WINDOW")
        if self.window_m:
            a, b, c, d = self.window_m
            if a >= b or c >= d or self.zoom:
                raise ValueError("VIZ_INVALID_WINDOW")
        return self

    zoom: Literal["maximum", "minimum"] | None = None
    bins: Annotated[StrictInt, Field(ge=1, le=512)] = 24


class Panel(Frozen):
    panel_id: Name
    slot: GridSlot
    renderer_id: Renderer
    sources: tuple[FieldRef | DifferenceRef, ...]
    colorbar_group: Name | None = None
    title: str = ""
    font_pt: Positive | None = None
    style: PanelStyle = PanelStyle()


class VizSpec(Frozen):
    schema_version: Literal["vizspec/1"] = "vizspec/1"
    layout: Layout
    panels: tuple[Panel, ...]
    colorbar_groups: tuple[ColorbarGroup, ...] = ()
    reference_overlays: tuple[ReferenceOverlay, ...] = ()


class S7Policy(Frozen):
    min_font_pt: Annotated[StrictFloat, Field(ge=5)] = 6.
    min_panel_width_pt: Annotated[StrictFloat, Field(ge=108)] = 108.
    min_panel_height_pt: Annotated[StrictFloat, Field(ge=81)] = 81.
    max_panels: Annotated[StrictInt, Field(ge=1, le=16)] = 16


class FieldData(Frozen):
    unit: str = ""
    values: tuple[StrictFloat, ...]
    points_m: tuple[tuple[StrictFloat, ...], ...] = ()
    support_sha256: Digest | None = None
    faces: tuple[tuple[StrictInt, ...], ...] = ()
    paths: tuple[tuple[StrictInt, ...], ...] = ()
    vectors: tuple[tuple[StrictFloat, ...], ...] = ()
    normal: tuple[StrictFloat, StrictFloat, StrictFloat] | None = None
    association: Literal["point", "cell"] = "point"
    source_indices: tuple[StrictInt, ...] = ()
    regions: tuple[tuple[str, StrictInt], ...] = ()
    region_roles: tuple[tuple[str, str, str, str], ...] = ()
    phase: str | None = None
    time_s: StrictFloat | None = None
    source_case: Digest | None = None
    continuous: bool = False
    breaks: tuple[StrictInt, ...] = ()
    x_unit: str = "m"

    @classmethod
    def from_mesh(cls, mesh, field_id, unit):
        """Freeze PyVista point scalars, including original surface connectivity."""
        surface = mesh.extract_surface() if not hasattr(mesh, "faces") else mesh
        surface = surface.triangulate()
        return cls(unit=unit, points_m=surface.points.tolist(),
                   values=surface.point_data[field_id].tolist(),
                   faces=surface.faces.reshape(-1, 4)[:, 1:].tolist())

    @classmethod
    def from_postop(cls, sample, unit, **support):
        """B1 line, streamline or scalar samples with separately verified support."""
        if isinstance(sample, dict):
            if sample.get("outside") or sample.get("requested") != len(sample["values"]):
                raise ValueError("VIZ_SUPPORT_MISMATCH")
            return cls(unit=unit, points_m=sample["points_m"], values=sample["values"])
        if sample and isinstance(sample[0], dict):
            points, values, paths = [], [], []
            for path in sample:
                n = len(path["points_m"])
                if n != len(path["values"]) or n < 2 or n < path["steps"]:
                    raise ValueError("VIZ_SUPPORT_MISMATCH")
                paths.append(tuple(range(len(points), len(points)+n)))
                points.extend(path["points_m"])
                values.extend(path["values"])
            return cls(unit=unit, points_m=points, values=values, paths=paths)
        return cls(unit=unit, values=sample, **support)


class ResolvedField(Frozen):
    panel_id: str
    data: FieldData
    sha256: Digest
    true_range: tuple[float, float]


class Scale(Frozen):
    group_id: str
    unit: str
    colormap: str
    scale: str
    true_range: tuple[float, float]
    bounds: tuple[float, float]
    constant_field: bool


class PlotBox(Frozen):
    panel_id: str
    font_pt: float
    rect_pt: tuple[float, float, float, float]
    group: str | None
    draw_bar: bool


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                                     separators=(",", ":")).encode()).hexdigest()


class RenderPlan(Frozen):
    spec: VizSpec
    fields: tuple[ResolvedField, ...]
    scales: tuple[Scale, ...]
    boxes: tuple[PlotBox, ...]
    plan_sha256: Digest

    def verify(self):
        if digest(self.model_dump(exclude={"plan_sha256"})) != self.plan_sha256:
            raise ValueError("VIZ_PLAN_DRIFT")


# dimension, multiplier, offset to SI. Offsets apply only to absolute operands.
_UNITS = {u: (u, 1., 0.) for u in (
    "1", "Pa", "K", "m", "s", "m/s", "m/s²", "m^2", "m^3", "kg", "kg/s", "kg/m^3",
    "W", "W/m^2", "W/m^3", "W/(m K)", "J/kg", "Hz", "N", "rad", "Pa s", "m^2/s", "1/s", "1/s^2", "iteration")}
_UNITS.update({"kPa": ("Pa", 1000., 0.), "MPa": ("Pa", 1e6, 0.), "bar": ("Pa", 1e5, 0.),
               "degC": ("K", 1., 273.15), "°C": ("K", 1., 273.15),
               "delta_degC": ("K", 1., 0.), "mm": ("m", .001, 0.),
               "cm": ("m", .01, 0.), "ms": ("s", .001, 0.), "%": ("1", .01, 0.)})


def _unit(name):
    if name not in _UNITS:
        raise ValueError("VIZ_UNKNOWN_UNIT")
    return _UNITS[name]


def _match(a, b, *, convert=False):
    if _unit(a)[0] != _unit(b)[0]:
        raise ValueError("VIZ_DIMENSION_MISMATCH")
    if a != b and not convert:
        raise ValueError("VIZ_UNIT_MISMATCH")


def _read(ref, resolver):
    _unit(ref.unit)
    raw = resolver(ref)
    try:
        data = FieldData.model_validate(raw.model_dump() if isinstance(raw, FieldData) else raw)
    except ValueError as exc:
        raise ValueError("VIZ_NONFINITE") from exc
    _match(data.unit, ref.unit)
    n = len(data.values)
    if not n:
        raise ValueError("VIZ_EMPTY_FIELD")
    if data.region_roles and len(data.region_roles) != len(data.regions):
        raise ValueError("VIZ_REGION_MISMATCH")
    if data.regions and (data.association != "cell" or sum(count for _, count in data.regions) != n
                         or any(count <= 0 for _, count in data.regions)):
        raise ValueError("VIZ_REGION_MISMATCH")
    if data.breaks and (tuple(sorted(set(data.breaks))) != data.breaks or min(data.breaks) < 1
                        or max(data.breaks) >= n):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if data.association == "cell":
        if len(data.faces) != n or not data.points_m or data.paths:
            raise ValueError("VIZ_SUPPORT_MISMATCH")
        n = len(data.points_m)
    if data.points_m and (len(data.points_m) != n or len(data.points_m[0]) not in (1, 2, 3)
                          or any(len(p) != len(data.points_m[0]) for p in data.points_m)):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    for cells, minimum in ((data.faces, 2 if data.association == "cell" else 3), (data.paths, 2)):
        if any(len(c) < minimum or min(c) < 0 or max(c) >= n or not data.points_m for c in cells):
            raise ValueError("VIZ_SUPPORT_MISMATCH")
    if data.source_indices and len(data.source_indices) != len(data.values):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if data.vectors and (len(data.vectors) != len(data.values) or len(data.vectors[0]) not in (2, 3)
                         or any(len(v) != len(data.vectors[0]) for v in data.vectors)):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    return data


def _interpolate(points, values, target, faces):
    """Map RHS to LHS in the affine span of RHS, never extrapolate."""
    from matplotlib.tri import LinearTriInterpolator, Triangulation
    from .planes import triangles

    origin = points[0]
    rank = np.linalg.matrix_rank(points-origin)
    basis = np.linalg.svd(points-origin, full_matrices=False)[2][:rank].T
    x, q = (points-origin) @ basis, (target-origin) @ basis
    if not rank or not np.allclose(q @ basis.T, target-origin, rtol=1e-12, atol=1e-14):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if rank == 1:
        order = x[:, 0].argsort()
        result = np.interp(q[:, 0], x[order, 0], values[order], left=np.nan, right=np.nan)
    elif rank == 2 and faces:
        mesh = Triangulation(*x.T, triangles=triangles(x, faces))
        result = LinearTriInterpolator(mesh, values)(*q.T).filled(np.nan)
    else:
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if not np.isfinite(result).all():
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    return result


def difference(ref: DifferenceRef, resolver) -> FieldData:
    return _subtract(ref, _read(ref.lhs, resolver), _read(ref.rhs, resolver))


def _subtract(ref, a, b):
    if (ref.lhs.field_id, ref.lhs.component) != (ref.rhs.field_id, ref.rhs.component):
        raise ValueError("VIZ_QUANTITY_MISMATCH")
    if a.time_s != b.time_s or ref.lhs.time_s != ref.rhs.time_s or a.phase != b.phase:
        raise ValueError("VIZ_TIME_OR_PHASE_MISMATCH")
    if a.regions or b.regions:
        if (a.regions != b.regions or a.region_roles != b.region_roles or
                (a.source_case != b.source_case or ref.lhs.run_id != ref.rhs.run_id)
                and not (a.region_roles and a.source_case and b.source_case)):
            raise ValueError("VIZ_REGION_MISMATCH")
    out = ref.output_unit if ref.output_unit is not None else a.unit
    _match(a.unit, b.unit, convert=ref.output_unit is not None)
    _match(a.unit, out, convert=True)
    if out in {"degC", "°C"}:
        out = "delta_degC"
    if a.association == "cell" or b.association == "cell":
        if (a.association != b.association or a.points_m != b.points_m or a.faces != b.faces
                or a.support_sha256 != b.support_sha256 or a.normal != b.normal):
            raise ValueError("VIZ_SUPPORT_MISMATCH")
        _, ma, ca = _unit(a.unit)
        _, mb, cb = _unit(b.unit)
        values = (np.array(a.values)*ma - np.array(b.values)*mb + (ca-cb)) / _unit(out)[1]
        return FieldData(unit=out, values=values.tolist(), points_m=a.points_m, faces=a.faces,
                         association="cell", normal=a.normal, support_sha256=a.support_sha256,
                         regions=a.regions, region_roles=a.region_roles, phase=a.phase,
                         time_s=a.time_s, source_indices=a.source_indices)
    if (not a.points_m or not b.points_m or a.x_unit != b.x_unit
            or len(a.points_m[0]) != len(b.points_m[0])
            or any(len(set(f.points_m)) != len(f.values) for f in (a, b))):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if (a.breaks or b.breaks or a.paths or b.paths) and (
            a.points_m != b.points_m or a.breaks != b.breaks or a.paths != b.paths):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if ref.alignment == "exact" and (a.support_sha256 != b.support_sha256
                                      or set(a.points_m) != set(b.points_m)):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if a.faces or (ref.alignment == "exact" and b.faces):
        def topology(data):
            return {frozenset(data.points_m[i] for i in face) for face in data.faces}
        if topology(a) != topology(b):
            raise ValueError("VIZ_SUPPORT_MISMATCH")
    order = (list(range(len(a.values))) if a.breaks or a.paths
             else sorted(range(len(a.values)), key=a.points_m.__getitem__))
    points = tuple(a.points_m[i] for i in order)
    index = {old: new for new, old in enumerate(order)}
    if set(points) == set(b.points_m):
        lookup = dict(zip(b.points_m, b.values))
        rhs = np.array([lookup[p] for p in points])
    else:
        rhs = _interpolate(np.asarray(b.points_m), np.asarray(b.values), np.asarray(points), b.faces)
    _, ma, ca = _unit(a.unit)
    _, mb, cb = _unit(b.unit)
    values = (np.array(a.values)[order]*ma - rhs*mb + (ca-cb)) / _unit(out)[1]
    return FieldData(unit=out, points_m=points, values=values.tolist(), x_unit=a.x_unit,
                     support_sha256=a.support_sha256, normal=a.normal, breaks=a.breaks,
                     faces=[[index[i] for i in c] for c in a.faces],
                     paths=[[index[i] for i in c] for c in a.paths])

def _scale(group, fields, delta):
    from matplotlib import colormaps

    for f in fields:
        _match(f.data.unit, group.unit)
    if group.colormap not in SEQUENTIAL | DIVERGING or group.colormap not in colormaps:
        raise ValueError("VIZ_COLORMAP_UNSAFE")
    a = min(f.true_range[0] for f in fields)
    b = max(f.true_range[1] for f in fields)
    lo, hi = group.requested_range or (a, b)
    if lo > a or hi < b:
        raise ValueError("VIZ_RANGE_CLIPPED")
    mode = group.scale
    if mode == "log" and (lo <= 0 or delta):
        raise ValueError("VIZ_SCALE_INVALID")
    if delta or mode == "symmetric":
        if group.colormap not in DIVERGING:
            raise ValueError("VIZ_COLORMAP_UNSAFE")
        mode = "symmetric"
        if group.requested_range and lo != -hi:
            raise ValueError("VIZ_SCALE_INVALID")
        extent = max(abs(lo), abs(hi)) or 1.
        lo, hi = -extent, extent
    elif lo == hi:
        pad = abs(a)*.05 or 1.
        lo, hi = a-pad, b+pad
    if group.nice_bounds and not group.requested_range and mode != "log":
        from .mpl_helpers import nice_colorbar_bounds

        start, stop, _, _ = nice_colorbar_bounds(lo, hi, 4, symmetric=mode == "symmetric")
        lo, hi = min(start, lo), max(stop, hi)
    return Scale(group_id=group.group_id, unit=group.unit, colormap=group.colormap,
                 scale=mode, true_range=(a, b), bounds=(lo, hi), constant_field=a == b)


def _boxes(spec, policy, groups):
    layout = spec.layout
    rows, cols = layout.rows, layout.cols
    gap, m = layout.gap_pt, layout.margins_pt
    if min(rows, cols) < 1:
        raise ValueError("VIZ_LAYOUT_INVALID")
    w = (layout.width_pt-2*m+gap)/cols
    h = (layout.height_pt-2*m+gap)/rows
    prior = []
    for i, p in enumerate(spec.panels):
        slot = p.slot
        r, c = slot.row, slot.col
        end_r, end_c = r+slot.rowspan, c+slot.colspan
        if (min(r, c) < 0 or min(slot.rowspan, slot.colspan) < 1 or end_r > rows or end_c > cols
                or any(r < y1 and end_r > y0 and c < x1 and end_c > x0 for y0, y1, x0, x1 in prior)):
            raise ValueError("VIZ_LAYOUT_INVALID")
        prior.append((r, end_r, c, end_c))
        font = (p.font_pt or layout.font_pt)*layout.scale_factor*p.style.scale_factor
        if not math.isfinite(font) or font < policy.min_font_pt:
            raise ValueError("VIZ_FONT_TOO_SMALL")
        group = groups[i]
        bar = group is not None and group not in groups[i+1:]
        chart = p.renderer_id in CHARTS
        legend = p.renderer_id == "cell_profile" or any(o.panel_id == p.panel_id for o in spec.reference_overlays) or len(p.sources) > 1
        left, bottom = (5*font, 4*font) if chart else (0., 0.)
        # Keep equally sized slots comparable even when only the last one draws the shared bar.
        if p.renderer_id == "bar_comparison" and p.style.categories:
            left = max(left, (1.6 + .58 * max(map(len, p.style.categories))) * font)
        right = (7*font if group else 0.) + (font if chart else 0.)
        top = (2.5*font if p.title else font) + (3*font if legend else 0.)
        width, height = w*slot.colspan-gap-left-right, h*slot.rowspan-gap-bottom-top
        # Matplotlib's Axes3D fits the projection in a square inside its axes.
        if p.renderer_id.endswith("_3d") and min(width, height) < max(
                policy.min_panel_width_pt, policy.min_panel_height_pt):
            raise ValueError("VIZ_PANEL_TOO_SMALL")
        if width < policy.min_panel_width_pt or height < policy.min_panel_height_pt:
            raise ValueError("VIZ_PANEL_TOO_SMALL")
        yield PlotBox(panel_id=p.panel_id, font_pt=font, group=group, draw_bar=bar,
                      rect_pt=(m+c*w+left, layout.height_pt-m-end_r*h+gap+bottom, width, height))


def compile_viz(spec: VizSpec, resolver, policy: S7Policy = S7Policy()) -> RenderPlan:
    from .macros import normalize_figure

    spec = normalize_figure(spec)
    policy = S7Policy.model_validate(policy.model_dump())
    if not 1 <= len(spec.panels) <= policy.max_panels:
        raise ValueError("VIZ_PANEL_LIMIT")
    groups = {g.group_id: g for g in spec.colorbar_groups}
    ids = {p.panel_id for p in spec.panels}
    if len(ids) != len(spec.panels) or len(groups) != len(spec.colorbar_groups):
        raise ValueError("VIZ_LAYOUT_INVALID")
    if any(o.panel_id not in ids for o in spec.reference_overlays):
        raise ValueError("VIZ_OVERLAY_INVALID")
    names = []
    for p in spec.panels:
        if p.renderer_id == "scene_3d":
            if len(p.style.layers_3d) != len(p.sources) or not p.style.layers_3d:
                raise ValueError("VIZ_INVALID_SCENE")
        elif p.style.layers_3d:
            raise ValueError("VIZ_INVALID_SCENE")
        if not p.sources or (len(p.sources) > 1 and p.renderer_id not in {"xy_profile", "convergence_curve", "scene_3d"}):
            raise ValueError("VIZ_INVALID_SOURCES")
        if p.colorbar_group and (p.colorbar_group not in groups or p.renderer_id in CHARTS):
            raise ValueError("VIZ_INVALID_GROUP")
        names.append(p.colorbar_group or (None if p.renderer_id in CHARTS else f"@{p.panel_id}"))
    if any(name.startswith("@") or name not in names for name in groups):
        raise ValueError("VIZ_INVALID_GROUP")
    boxes = tuple(_boxes(spec, policy, names))
    members, deltas, fields = {}, set(), []
    cache = {}

    def resolve(ref):
        if ref not in cache:
            cache[ref] = _read(ref, resolver)
        return cache[ref]

    for p, group in zip(spec.panels, names):
        first = None
        for position, ref in enumerate(p.sources):
            layer = p.style.layers_3d[position].renderer_id if p.style.layers_3d else p.renderer_id
            delta = isinstance(ref, DifferenceRef)
            data = _subtract(ref, resolve(ref.lhs), resolve(ref.rhs)) if delta else resolve(ref)
            if p.renderer_id == "cell_profile" and (not p.style.profile_m or data.association != "cell"):
                raise ValueError("VIZ_PROFILE_REQUIRED")
            if p.style.vectors and (p.renderer_id != "contour_2d" or not data.vectors):
                raise ValueError("VIZ_VECTOR_REQUIRED")
            if p.renderer_id == "vector_quiver" and data.association == "cell":
                points = np.asarray(data.points_m)
                data = FieldData(unit=data.unit, values=data.values, vectors=data.vectors, normal=data.normal,
                                 points_m=[points[list(f)].mean(0).tolist() for f in data.faces])
            if data.association == "cell" and (layer in {"xy_profile", "convergence_curve",
                    "streamline_3d", "streamtube_3d"}):
                raise ValueError("VIZ_SUPPORT_MISMATCH")
            if p.style.layers_3d:
                if not data.points_m or len(data.points_m[0]) != 3:
                    raise ValueError("VIZ_SUPPORT_MISMATCH")
                if layer.startswith("stream") and not data.paths:
                    raise ValueError("VIZ_PATHS_REQUIRED")
                if not layer.startswith("stream") and not data.faces:
                    raise ValueError("VIZ_FACES_REQUIRED")
            if layer == "streamtube_3d" and not p.style.tube_radius_m:
                raise ValueError("VIZ_TUBE_RADIUS_REQUIRED")
            if first is not None:
                _match(first.unit, data.unit)
                _match(first.x_unit, data.x_unit)
            first = data
            if p.renderer_id in {"xy_profile", "convergence_curve"}:
                _unit(data.x_unit)
            if p.renderer_id == "vector_quiver" and not data.vectors:
                raise ValueError("VIZ_VECTOR_REQUIRED")
            for o in spec.reference_overlays:
                if o.panel_id == p.panel_id and (p.renderer_id not in {"xy_profile", "convergence_curve"}
                                                or o.x_unit != data.x_unit or o.y_unit != data.unit):
                    raise ValueError("VIZ_OVERLAY_INVALID")
            field = ResolvedField(panel_id=p.panel_id, data=data, sha256=digest(data.model_dump()),
                                  true_range=(min(data.values), max(data.values)))
            fields.append(field)
            if group:
                if group not in groups:
                    groups[group] = ColorbarGroup(group_id=group, unit=data.unit, nice_bounds=True,
                                                  colormap="coolwarm" if delta else "viridis")
                if delta:
                    deltas.add(group)
                members.setdefault(group, []).append(field)
    scales = tuple(_scale(g, members[name], name in deltas) for name, g in groups.items())
    plan = RenderPlan(spec=spec, boxes=boxes, fields=fields, scales=scales, plan_sha256="0"*64)
    return plan.model_copy(update={"plan_sha256": digest(plan.model_dump(exclude={"plan_sha256"}))})
