"""Compose scientific comparisons without modifying the observation selectors."""
from __future__ import annotations

from .vizspec import GridSlot


def validate_question(spec, purpose):
    if purpose == "field":
        return
    maps = [p for p in spec.panels if p.renderer_id == "contour_2d"]
    cuts = [p for p in spec.panels if p.renderer_id == "cell_profile"]
    pairs = [(p, q) for p in maps for q in cuts if p.sources == q.sources and
             p.style.profile_m and q.style.profile_m == p.style.profile_m]
    if purpose == "interpolation":
        if not any(p.style.display == "cell" and other.style.display != "cell" and
                   p.style.window_m == other.style.window_m and p.colorbar_group and
                   p.colorbar_group == other.colorbar_group and q == line
                   for p, q in pairs for other, line in pairs):
            raise ValueError("VIZ_RAW_RECONSTRUCTION_PAIR_REQUIRED")
    elif purpose == "hotspots":
        if not any(p.style.window_m == other.style.window_m and
                   q.style.profile_m == line.style.profile_m and p.style.mark_peak and
                   other.style.mark_peak and p.colorbar_group and p.colorbar_group == other.colorbar_group and
                   p.sources != other.sources and
                   all(r.kind == "field" and r.field_id == "temperature"
                       for r in (p.sources[0], other.sources[0]))
                   for p, q in pairs for other, line in pairs):
            raise ValueError("VIZ_MATCHED_HOTSPOTS_REQUIRED")


def arrange(spec, width, config, request):
    """Try whole comparison rows first, keeping a lone profile across all columns."""
    from math import ceil
    if not spec.panels:
        raise ValueError("VIZ_PANEL_LIMIT")
    size = config["font_size_pt"]
    maps = [p for p in spec.panels if p.renderer_id != "cell_profile"]
    if request.purpose == "interpolation":
        maps.sort(key=lambda p: (0 if p.style.locator_m else 1 if p.style.display == "cell" else 2))
    cuts = [p for p in spec.panels if p.renderer_id == "cell_profile"]
    layout = spec.layout
    gap = min(layout.gap_pt, 9.)
    margin = min(layout.margins_pt, 10.)
    maximum = config.get("max_height_mm", float("inf"))*72/25.4
    candidates = []
    from .vizspec import CHARTS
    charts = any(p.renderer_id in CHARTS for p in spec.panels)
    for cols in range(1, max(len(maps), len(cuts))+1):
        slot = (width-2*margin+gap)/cols-gap
        if slot < 108+7*size:
            continue
        rows = ceil(len(maps)/cols)+ceil(len(cuts)/cols)
        if len(cuts) >= 2 and cols > len(cuts):
            continue
        # Fit at final size including title, legends, ticks and gutters.
        min_row = 81+gap+(9.5 if charts else 3)*size
        preferred = max(min_row+9, min(255., slot-4*size))
        available = (maximum-2*margin+gap)/rows
        split = available < min_row
        if split and not request.allow_split:
            continue
        per_page = rows if not split else int((maximum-2*margin+gap)//min_row)
        if not per_page:
            continue
        row = min(preferred, (maximum-2*margin+gap)/per_page)
        occupied = sum(min((slot-7*size)**2, (row-gap-2.5*size)**2)
                       if not p.style.window_m else
                       min(slot-7*size, (row-gap-2.5*size)*(p.style.window_m[1]-p.style.window_m[0])
                           /(p.style.window_m[3]-p.style.window_m[2]))**2 for p in maps)
        together = (not cuts or len(cuts) == 1 and len(maps) <= cols
                    or len(cuts) == cols and len(maps) % cols == 0)
        score = (-ceil(rows/per_page), together, occupied, -rows)
        candidates.append((score, cols, rows, per_page, row))
    if not candidates:
        raise ValueError("VIZ_NO_FEASIBLE_LAYOUT: allow_split or increase print dimensions")
    _, cols, rows, per_page, row = max(candidates)
    arranged = []
    for group in (maps, cuts):
        first = 0 if group is maps else ceil(len(maps)/cols)
        for i, panel in enumerate(group):
            slot = GridSlot(row=first+i//cols, col=i%cols,
                            colspan=cols if len(group)==1 else 1)
            arranged.append(panel.model_copy(update={"slot": slot}))
    if per_page < rows:
        config["rows_per_sheet"] = per_page
    layout = layout.model_copy(update=dict(cols=cols, rows=rows, width_pt=width,
                                           height_pt=row*rows+2*margin-gap,
                                           margins_pt=margin, gap_pt=gap))
    return spec.model_copy(update=dict(layout=layout, panels=tuple(arranged)))


def sheets(plan, count):
    """Page-local boxes. Preserve global physical scales, selectors and panel letters."""
    from .vizspec import _boxes, S7Policy, RenderPlan, digest
    full = plan.spec.layout
    if not count:
        return [plan]
    pitch = (full.height_pt-2*full.margins_pt+full.gap_pt)/full.rows
    pages = []
    for start in range(0, full.rows, count):
        panels = tuple(p.model_copy(update={"slot": p.slot.model_copy(update={"row": p.slot.row-start})})
                       for p in plan.spec.panels if start <= p.slot.row < start+count)
        ids = {p.panel_id for p in panels}
        rows = min(count, full.rows-start)
        layout = full.model_copy(update=dict(rows=rows, height_pt=pitch*rows+2*full.margins_pt-full.gap_pt))
        names = [b.group for b in plan.boxes if b.panel_id in ids]
        spec = plan.spec.model_copy(update=dict(layout=layout, panels=panels,
                    colorbar_groups=tuple(g for g in plan.spec.colorbar_groups if g.group_id in names),
                    reference_overlays=tuple(o for o in plan.spec.reference_overlays if o.panel_id in ids)))
        page = RenderPlan(spec=spec, fields=[f for f in plan.fields if f.panel_id in ids],
                          scales=[s for s in plan.scales if s.group_id in names],
                          boxes=tuple(_boxes(spec, S7Policy(min_font_pt=min(b.font_pt for b in plan.boxes)), names)), plan_sha256="0"*64)
        pages.append(page.model_copy(update={"plan_sha256":digest(page.model_dump(exclude={"plan_sha256"}))}))
    return pages
