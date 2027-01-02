"""Render only committed, hash-verified fields. Coordinates are in the solver frame (m)."""
from __future__ import annotations

import numpy as np

from omp_platform.post.cff_reader import read_cff_face_field_merged, extract_wall_yplus_stats
from omp_platform.post.sections import cell_grid, geometry, section
from omp_platform.post.solve_evidence import audit_run_flux, terminal_observation, verified_solution
from omp_platform.verdicts import Verdict
from .planes import can_reconstruct


def _outline(grid, camera):
    """Include smooth outer contours, which feature edges alone omit on round pipes."""
    import pyvista as pv
    from vtkmodules.vtkFiltersGeometry import vtkDataSetSurfaceFilter
    from vtkmodules.vtkFiltersHybrid import vtkPolyDataSilhouette

    elev, azim = np.deg2rad(camera)
    direction = np.array([np.cos(elev)*np.cos(azim), np.cos(elev)*np.sin(azim), np.sin(elev)])
    # VTK tests strict opposite signs. Break ties on exactly edge-on facets for
    # visibility only. All vertices and the camera used to draw them stay unchanged.
    direction += np.sqrt(np.finfo(float).eps) * np.array([1., np.sqrt(2.), np.sqrt(3.)])
    exterior = vtkDataSetSurfaceFilter()
    exterior.SetInputData(grid)
    exterior.Update()
    surface = pv.wrap(exterior.GetOutput()).triangulate()
    contour = vtkPolyDataSilhouette()
    contour.SetInputData(surface)
    contour.SetDirectionToSpecifiedVector()
    contour.SetVector(*direction)
    contour.SetEnableFeatureAngle(True)
    contour.SetFeatureAngle(40.)
    contour.SetBorderEdges(True)
    contour.Update()
    lines = pv.wrap(contour.GetOutput())
    return lines.points[lines.lines.reshape(-1, 3)[:, 1:]] if lines.n_lines else None


def render_declarative(figure, resolver, root, *, figure_id="figure", policy=None):
    """Compile and verify an offline figure. External resolvers cannot attest a Run."""
    from .execute import execute
    from .vizspec import S7Policy, compile_viz

    return execute(compile_viz(figure, resolver, policy or S7Policy()), root, figure_id)


def render_solution(store, figure_id, template, preset, **overrides):
    if "resolver" in overrides:
        from ..security import resolve_confined_path
        from .macros import Macro, normalize_figure
        from .templates import FIGURE_PRESETS

        resolver = overrides.pop("resolver")
        policy = overrides.pop("policy", None)
        if isinstance(template, str):
            template = dict(macro=template, **overrides)
        elif overrides:
            raise ValueError("VIZ_MACRO_ARGS")
        if isinstance(template, Macro):
            template = template.model_dump()
        if isinstance(template, dict) and "macro" in template and template.get("layout") is None:
            figure = normalize_figure(template)
            style = FIGURE_PRESETS[preset]
            layout = figure.layout.model_copy(update={"dpi": style["dpi"], "font_pt": style["font_size_pt"]})
            template = figure.model_copy(update={"layout": layout})
        root = resolve_confined_path("work/exploratory_figures", [store.run_dir])
        root.mkdir(parents=True, exist_ok=True)
        return render_declarative(template, resolver, root, figure_id=figure_id, policy=policy)

    from ..post.facts import read_assessment_facts
    from ..store._publication import Publication

    grant = store.get_active_grant()
    if not grant:
        raise ValueError('delivery_grant_required')
    store.verify_execution_interval(grant['grant_id'], ['deliver'])
    with Publication(store, 'figures', 'figure_render', grant_id=grant['grant_id']) as publication:
        facts = read_assessment_facts(store, depth='full')
        receipt, source = verified_solution(facts, verify_fields=True)
        publication.dependencies = dict(tx_id=source['tx_id'], receipt_sha256=source['receipt_sha256'],
                                        case_sha256=receipt['cas_sha256'], solution_sha256=receipt['dat_sha256'])

        def guard():
            if facts.changed_dependencies(store) & {'numerical', 'inputs'}:
                raise ValueError('basis_changed')

        publication.guard = guard
        from .controlled import render_set
        return render_set(store, publication, facts.spec, receipt, source, figure_id, template,
                          preset, **overrides)


def legacy_plan(store, spec, receipt, item, options, backend):
    """Translate archived selectors into data, never a second drawing pipeline."""
    from .offline import prepare

    template = item.get("macro") or item.get("layout")
    folder = store.run_dir / "solve/final"
    case, data = folder / "final.cas.h5", folder / "final.dat.h5"
    panels, values, measures = [], {}, []
    meta = {"preset": options["preset"], "frame": "solver_SI"}
    multi = options.get("width_mm", 85 if options["preset"] == "sci-single-col" else 180) >= 145

    def add(name, kind, field, title, group=None, **style):
        values[name] = {"value": field}
        ref = dict(run_id="self", observation_id=name, field_id="value", unit=field["unit"])
        panels.append(dict(panel_id=name, renderer_id=kind, title=title, sources=[ref],
                           style=style, colorbar_group=group))

    def surface(points, faces, scalar, unit, continuous=False):
        return dict(points_m=np.asarray(points, float).tolist(), faces=[list(map(int, f)) for f in faces],
                    values=np.asarray(scalar, float).tolist(), unit=unit, association="cell", continuous=continuous)

    if template == "convergence_dashboard":
        rows = _diagnostic_rows(spec, terminal_observation(store) or {}, audit_run_flux(store, spec))
        for name, unit, entries in zip(("Residual / limit", "Temperature (K)", "Balance / limit"),
                                        ("1", "K", "1"), rows):
            add(name, "bar_comparison", dict(values=[v for _, v in entries], unit=unit), name,
                categories=[key for key, _ in entries])
        meta.update(panel_rows=rows, source_field="terminal_diagnostics", unit="per_panel")
    elif template == "boundary_layer_yplus_panel":
        points, faces, zones, _ = geometry(case)
        walls = sorted({bc["zone"] for bc in spec["expanded_boundaries"].values() if bc["kind"] == "wall"})
        ids = np.concatenate([np.arange(len(faces))[zones[z]] for z in walls])
        y = read_cff_face_field_merged(data, "SV_WALL_YPLUS")["values"][ids]
        stats = extract_wall_yplus_stats(case, data)
        if set(stats["zones"]) != set(walls) or stats["overall"]["finite_count"] != len(ids):
            raise ValueError("Wall map and histogram coverage differ")
        bands = stats["overall"]["bands_pct"]
        add("wall", "slice_3d" if points.shape[1] == 3 else "contour_2d",
            surface(points, [faces[i] for i in ids], y, "1"), "Wall y+")
        add("five_bands", "bar_comparison", dict(unit="%", values=list(bands.values())),
            "Wall faces (%)", categories=list(bands))
        meta.update(source_field="yplus", unit="1", bands_pct=bands)
    elif template in ("contour_2d", "multi_branch_shared_colorbar", "geometry_locator_sections"):
        adjacent = set()
        grid = cell_grid(case, data, adjacent=adjacent)
        grid.cell_data["source_cell"] = np.arange(len(grid.cell_data["speed"]))
        points = grid.points
        if template == "contour_2d":
            if receipt["pair"]["dimension"] != 2:
                raise ValueError("Planar field required")
            name, unit = ("temperature", "K") if "temperature" in grid.cell_data else ("speed", "m/s")
            faces = grid.irregular_faces
            field = surface(points[:, :2], faces, grid.cell_data[name], unit,
                            can_reconstruct(faces, grid.cell_data["source_cell"], adjacent))
            add("plane", "contour_2d", field, f"{name.capitalize()} ({unit})", "field")
            meta.update(source_field=name, unit=unit)
            dx, dy = np.ptp(points[:, :2], axis=0)
            if dy < .12 * dx:
                lo, bottom = points[:, :2].min(axis=0)
                ranges = [[lo, lo + .1*dx], [lo + .9*dx, lo + dx]]
                for label, (a, b) in zip(("Left", "Right"), ranges):
                    add(label, "contour_2d", field, f"{label}   {a:g} to {b:g} m".replace("-", "−"), "field",
                        window_m=[a, b, bottom, bottom + dy])
                meta["detail_x_ranges_m"] = ranges
        else:
            locator = template == "geometry_locator_sections"
            axis = int(np.argmax(np.ptp(points, axis=0)))
            normal = np.eye(3)[axis]
            positions, planes = [], []
            # Interpret the historical macro convention only for old, implicit selectors.
            meta["section_selector"] = dict(version="legacy/v1", axis=axis, rule="fraction_of_bounds",
                                            fractions=np.linspace(.151, .851, 4 if locator else 3).tolist())
            for i, fraction in enumerate(meta["section_selector"]["fractions"]):
                origin = list(grid.center)
                origin[axis] = points[:, axis].min() + fraction * np.ptp(points[:, axis])
                cut, measurement = section(grid, origin, normal, "speed")
                measures.append(measurement)
                positions.append(float(origin[axis]))
                faces = cut.regular_faces
                planes.append(cut.points[faces])
                field = surface(np.delete(cut.points, axis, axis=1), faces, cut.cell_data["speed"], "m/s",
                                can_reconstruct(faces, cut.cell_data["source_cell"], adjacent))
                add(f"cut{i+1}", "contour_2d", field, f"{'xyz'[axis]} = {origin[axis]:.4g} m", "field")
            if locator:
                triangles = np.concatenate(planes).reshape(-1, 3)
                add("station", "locator_3d", surface(triangles, np.arange(len(triangles)).reshape(-1, 3),
                    np.repeat(positions, [len(p) for p in planes]), "m"), "Section locations",
                    outline=_outline(grid, (28, -65)))
                panels.insert(0, panels.pop())
                add("means", "xy_profile", dict(points_m=[[x] for x in positions], unit="m/s",
                    values=[m["area_mean"] for m in measures]), "Area mean", x_label="Position (m)")
            meta.update(sections=measures, source_field="speed", unit="m/s")
    else:
        raise ValueError("VIZ_EXPLICIT_JOB_REQUIRED")
    n = len(panels)
    cols = 2 if multi and n in (2, 6) else 1
    rows = (n + cols - 1) // cols
    for i, p in enumerate(panels):
        p["slot"] = dict(row=i//cols, col=i%cols)
    groups = [dict(group_id="field", unit=meta["unit"], colormap="viridis")] if any(
        p["colorbar_group"] for p in panels) else []
    layout = dict(rows=rows, cols=cols, width_pt=240*cols, height_pt=182*rows)
    if template == "convergence_dashboard":
        layout.update(width_pt=430 if multi else 240, height_pt=185*rows)
    doc = dict(fields={"self": values}, publication=options, vizspec=dict(
        panels=panels, layout=layout, colorbar_groups=groups))
    plan, inputs, style = prepare(doc, store.run_dir, backend=backend)
    if plan.scales:
        meta["shared_colorbar_range"] = list(plan.scales[0].true_range)
    return plan, inputs, style, {"legacy_intent": item, "publication": options}, meta


def _diagnostic_rows(spec, obs, audit):
    """Require measured values and explicit limits. Ratios keep zero and every failed check."""
    import math

    def number(value, *, positive=False):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError('missing or invalid measurement')
        if positive and value <= 0:
            raise ValueError('invalid tolerance')
        return float(value)

    stages = obs.get('stages') or []
    last = (stages[-1].get('last') or {}).get('values') if stages else None
    stage = spec['execution']['stages'][-1]
    criteria = (stage.get('monitor') or {}).get('residual_limits') or stage.get('residual_targets')
    regions = audit.get('regions')
    matrix = audit.get('matrix')
    if not last or not criteria or not regions or not matrix:
        raise ValueError('incomplete convergence dashboard')

    residuals = []
    for key, limit in criteria.items():
        residual = number(last.get(key))
        if residual < 0:
            raise ValueError('negative residual')
        residuals.append((key, residual / number(limit, positive=True)))
    temperatures = [(name, number(row.get('volume_average_k'))) for name, row in sorted(regions.items())]
    balances = []
    for row in matrix:
        if not row.get('metric') or row.get('verdict') not in ('EVIDENCE-COMPLETE', 'FAIL'):
            raise ValueError('unverified conservation check')
        ratio = abs(number(row.get('observed'))) / number(row.get('tolerance'), positive=True)
        balances.append((row['metric'], ratio))
    if any(not math.isfinite(x) for group in (residuals, balances) for _, x in group):
        raise ValueError('non-finite ratio')
    return residuals, temperatures, balances
