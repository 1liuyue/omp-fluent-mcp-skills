"""Native cell weights and common planar support for regional comparisons."""
from __future__ import annotations

import csv
import json

import numpy as np

from .planes import project
from .regions import polygons_for


def distribution(values, weights):
    """Weighted right-continuous ECDF. A repeated value contributes one jump."""
    values, weights = np.asarray(values, float), np.asarray(weights, float)
    if (not len(weights) or weights.shape != values.shape or values.ndim != 1 or
            not np.isfinite(values).all() or not np.isfinite(weights).all() or
            np.any(weights < 0) or not weights.sum() > 0):
        raise ValueError("VIZ_INVALID_WEIGHTS")
    valid = weights > 0
    x, inv = np.unique(values[valid], return_inverse=True)
    mass = np.bincount(inv, weights=weights[valid])
    total = mass.sum()
    mean = np.average(x, weights=mass)
    std = np.sqrt(np.average((x-mean)**2, weights=mass))
    cumulative = np.cumsum(mass)
    fractions = cumulative/cumulative[-1]
    info = dict(area_m2=float(total), mean=float(mean), std=float(std), minimum=float(x[0]),
                maximum=float(x[-1]), p95=float(x[np.searchsorted(fractions, .95)]),
                valid_count=int(valid.sum()))
    return info, x, fractions


def parts(field, name):
    import shapely
    d = field.data
    offset = 0
    for i, (region, n) in enumerate(d.regions):
        if region == name:
            xy, _ = project(d.points_m, normal=d.normal)
            cuts = slice(offset, offset+n)
            polys = polygons_for(xy, d.faces[cuts])
            if not shapely.is_valid(polys).all():
                raise ValueError("VIZ_INVALID_AREAS")
            surface = shapely.coverage_union_all(polys)
            if not surface.is_valid:
                raise ValueError("VIZ_REGION_OVERLAP")
            role = d.region_roles[i] if d.region_roles else None
            return polys, surface, role, np.array(d.values[cuts]), offset
        offset += n
    raise ValueError("VIZ_UNKNOWN_REGION")


def clipped_areas(polys, surface):
    """Clip boundary cells only. Spatial coverage does not imply material identity."""
    import shapely
    shapely.prepare(surface)
    full = shapely.covers(surface, polys)
    cut = ~full & shapely.intersects(surface, polys)
    weights = np.zeros(len(polys))
    weights[full] = shapely.area(polys[full])
    weights[cut] = shapely.area(shapely.intersection(polys[cut], surface))
    if not np.isclose(weights.sum(), surface.area, atol=0, rtol=1e-8):
        raise ValueError("VIZ_COVERAGE_DRIFT")
    return weights


def domain(data):
    from .planes import plane_basis
    if len(data.points_m[0]) == 2:
        return ("xy",)
    if data.normal is None:
        raise ValueError("VIZ_PLANE_REQUIRED")
    basis = plane_basis(data.normal)
    return (data.normal, float(np.dot(data.points_m[0], np.cross(*basis.T))))


def regional_curves(plan, region):
    import shapely
    panels = {p.panel_id: p for p in plan.spec.panels}
    sources = {}
    for index, field in enumerate(plan.fields):
        panel = panels[field.panel_id]
        if panel.renderer_id != "contour_2d":
            continue
        ref = panel.sources[0]
        if ref.kind != "field":
            raise ValueError("VIZ_ORIGINAL_REQUIRED")
        sources.setdefault(ref, (index, field))
    if not sources:
        raise ValueError("VIZ_AREA_REQUIRED")
    support = []
    for ref, (index, field) in sources.items():
        data = field.data
        polys, surface, role, values, offset = parts(field, region)
        quantity = (ref.field_id, ref.component, data.unit, data.phase, data.time_s, domain(data))
        support.append((ref, index, polys, surface, role, values, offset, quantity))
    if any(rec[-1] != support[0][-1] for rec in support):
        raise ValueError("VIZ_COMPARISON_MISMATCH")
    common = None
    reason = "single_source"
    if len(support) > 1:
        if all(rec[4] and rec[4] == support[0][4] for rec in support):
            from functools import reduce
            intersection = reduce(shapely.intersection, (r[3] for r in support))
            if intersection.area > 0:
                common = intersection
            reason = "matched" if common is not None else "no_overlap"
        else:
            reason = "unverified_region_identity"
    for ref, index, polys, surface, role, values, offset, quantity in support:
        for scope in ("native", "common"):
            if scope == "common" and common is None:
                continue
            weights = shapely.area(polys) if scope == "native" else clipped_areas(polys, common)
            stats, x, fraction = distribution(values, weights)
            meta = dict(region=region, run=ref.run_id, observation=ref.observation_id,
                        column=index, offset=offset, role=role, quantity=quantity[0], unit=quantity[2],
                        std_unit="K" if quantity[2] in ("degC", "°C") else quantity[2],
                        scope=scope, comparison=reason, coverage=1.0 if scope == "native" else stats["area_m2"]/surface.area, **stats)
            yield meta, x, fraction, weights


def draw_distributions(plan, stage, key, style):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from .print_bundle import export_print
    files = []
    for j, name in enumerate(style.get("distribution_regions", ())):
        stem = f"{key}.distribution-{j}"
        curves = list(regional_curves(plan, name))
        stats = [c[0] for c in curves]
        scopes = list(dict.fromkeys(s["scope"] for s in stats))
        with (stage/f"{stem}.csv").open("w", encoding="utf-8-sig", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(["column", "scope", "index", "area_m2"])
            for s, _, _, weights in curves:
                writer.writerows((s["column"], s["scope"], s["offset"]+i, w) for i, w in enumerate(weights))
        width = style["width_mm"]/25.4
        vertical = width < 5
        size = (width, 2.55*(len(scopes) if vertical else 1))
        fig = Figure(figsize=size, dpi=style["dpi"])
        FigureCanvasAgg(fig)
        axes = fig.subplots(len(scopes) if vertical else 1, 1 if vertical else len(scopes),
                            squeeze=False, sharex=True, sharey=True).ravel()
        for i, (ax, scope) in enumerate(zip(axes, scopes, strict=True)):
            subset = [row for row in curves if row[0]["scope"] == scope]
            for k, (s, x, fractions, _) in enumerate(subset):
                ax.step(np.r_[x[0], x], np.r_[0, fractions], where="post",
                        color=("#236091", "#ba491a", "#20765c", "#623ea2")[k%4],
                        linestyle=("-", "--", "-.", ":")[k%4], label=s["run"]+" / "+s["observation"])
            unit = s["unit"].replace("degC", "°C")
            ax.set(xlabel=f"{s['quantity'].capitalize()} ({unit})", ylim=(-.02, 1.03))
            if not i or vertical:
                ax.set_ylabel("Cumulative area fraction")
            ax.grid(axis="y", color=".88", lw=.5)
            ax.set_title(name + (" / native area" if scope == "native" else " / common area"))
            ax.legend(loc="lower right")
        if style.get("journal") == "nature" and len(axes) > 1:
            letters = {str(i): chr(97+i) for i in range(len(axes))}
            for i, ax in enumerate(axes):
                ax.set_title(letters[str(i)], loc="left", fontweight="bold", fontsize=8, fontstyle="normal")
        else:
            letters = {}
        fig.tight_layout(pad=1.4)
        path = stage/f"{stem}.png"
        fig.savefig(path)
        qc = export_print(fig, path, dict(style, panel_letters=letters))
        fig.clear()
        payload = dict(curves=stats, print_qc=qc)
        (stage/f"{stem}.json").write_text(json.dumps(payload, allow_nan=False), encoding="utf8")
        files.append(stem)
    return files
