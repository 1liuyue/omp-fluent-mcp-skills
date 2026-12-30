"""Render only committed, hash-verified fields. Coordinates are in the solver frame (m)."""
from __future__ import annotations

import numpy as np

from omp_platform.post.cff_reader import read_cff_face_field_merged, extract_wall_yplus_stats
from omp_platform.post.sections import cell_grid, geometry, section
from omp_platform.post.solve_evidence import audit_run_flux, terminal_observation, verified_solution
from omp_platform.verdicts import Verdict
from .audit import check_colorbar_ticks
from .field_display import plane_fields
from .mpl_helpers import nice_colorbar_bounds, print_style
from .publication import publish
from .renderer import prepare_figure_recipe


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
        if not any(figure.get('macro') == template for figure in facts.spec.get('figures', [])):
            raise ValueError('unplanned_template_or_backend')
        receipt, source = verified_solution(facts, verify_fields=True)
        publication.dependencies = dict(tx_id=source['tx_id'], receipt_sha256=source['receipt_sha256'],
                                        case_sha256=receipt['cas_sha256'], solution_sha256=receipt['dat_sha256'])

        def guard():
            if facts.changed_dependencies(store) & {'numerical', 'inputs'}:
                raise ValueError('basis_changed')

        publication.guard = guard
        return _render_solution(store, publication, facts.spec, receipt, source,
                                figure_id, template, preset, **overrides)


def _render_solution(store, publication, spec, receipt, source, figure_id, template, preset, **overrides):
    try:
        import pyvista
        import matplotlib
        import pymupdf
    except ImportError as exc:
        return {'status':'unavailable', 'reason':str(exc), 'verdict':Verdict.UNKNOWN.value}
    root = store.run_dir / 'solve/final'
    case, data = root / 'final.cas.h5', root / 'final.dat.h5'
    if template == 'convergence_dashboard':
        return _render_convergence_dashboard(store, publication, figure_id, preset, spec, receipt, source, **overrides)
    panels, positions, measures, planes = [], [], [], []
    edges = None
    camera = [28, -65]
    field, unit = 'speed', 'm/s'
    bands = None
    locator = template == 'geometry_locator_sections'
    walls = template == 'boundary_layer_yplus_panel'
    if walls:
        points, faces, zones, _ = geometry(case)
        yplus = read_cff_face_field_merged(data, 'SV_WALL_YPLUS')['values']
        ids = np.concatenate([np.arange(len(faces))[zones[bc['zone']]]
                              for r, bc in spec['expanded_boundaries'].items() if bc['kind']=='wall'])
        panels.append(([points[faces[i]] for i in ids], yplus[ids], 'Wall distance'))
        wall_stats = extract_wall_yplus_stats(case, data)
        bound_walls = {bc['zone'] for r, bc in spec['expanded_boundaries'].items() if bc['kind']=='wall'}
        if set(wall_stats['zones']) != bound_walls or wall_stats['overall']['finite_count'] != len(ids):
            raise ValueError('Wall map and histogram coverage differ')
        bands = wall_stats['overall']['bands_pct']
        field, unit = 'wall y+', '1'
    else:
        grid = cell_grid(case, data)
        points = grid.points
        if template == 'contour_2d':
            if receipt['pair']['dimension'] != 2:
                raise ValueError('Planar field required')
            if 'temperature' in grid.cell_data:
                field, unit = 'temperature', 'K'
            panels.append(([points[ids,:2] for ids in grid.irregular_faces], grid.cell_data[field], 'Full domain'))
        elif locator or template == 'multi_branch_shared_colorbar':
            if locator:
                edges = _outline(grid, camera)
            axis = int(np.argmax(np.ptp(points,axis=0)))
            normal = np.eye(3)[axis]
            # Interior cuts, excluding exact cell interfaces. A single Run compares stations, not design points.
            for fraction in np.linspace(.151, .851, 4 if locator else 3):
                origin = list(grid.center)
                origin[axis] = points[:,axis].min() + fraction*np.ptp(points[:,axis])
                cut, measurement = section(grid, origin, normal, field)
                positions.append(float(origin[axis]))
                if locator:
                    planes.append(cut.points[cut.regular_faces])
                measures.append(measurement)
                uv = np.delete(cut.points, axis, axis=1)
                panels.append((uv[cut.regular_faces], cut.cell_data[field], f'{"xyz"[axis]} = {origin[axis]:.4g} m'.replace('-', '−')))
        else:
            raise ValueError('Unsupported verified-field template')
    arrays = [v for _,v,_ in panels]
    if any(not v.size or not np.isfinite(v).all() for v in arrays):
        raise ValueError('Incomplete field coverage')
    recipe, available = prepare_figure_recipe(figure_id=figure_id, template=template, backend='pyvista',
                                              preset=preset, source_field=field, unit=unit,
                                              panel_data=arrays, **overrides)
    if recipe['resolved_backend'] == 'unavailable':
        return dict(status='unavailable', available_backends=available, image_rendered=False,
                    verdict=Verdict.UNKNOWN.value)
    recipe.update(source=source, case_sha256=receipt['cas_sha256'], solution_sha256=receipt['dat_sha256'],
                  frame='solver_SI', sections=measures, bands_pct=bands, camera=camera,
                  vtk=pyvista.vtk_version_info[:3])
    with print_style(preset, recipe['preset_spec']) as style:
        recipe['preset_spec'] = style
        return _draw_solution(store, recipe, points, panels, planes, positions, edges, publication=publication)


def _draw_solution(store, recipe, points, panels, planes, positions, edges, *, publication=None):
    from matplotlib.figure import Figure
    from mpl_toolkits.mplot3d.art3d import Line3DCollection, Poly3DCollection

    template, config = recipe['template'], recipe['preset_spec']
    locator = template == 'geometry_locator_sections'
    walls = template == 'boundary_layer_yplus_panel'
    planar = template == 'contour_2d'
    width = config['width_mm']
    narrow = width < 125
    lo, hi, ticks, labels = nice_colorbar_bounds(*recipe['shared_colorbar_range'], target_intervals=4 if narrow else 5)
    tick_check = check_colorbar_ticks(ticks, labels, true_range=tuple(recipe['shared_colorbar_range']))
    if tick_check['verdict'] != 'EVIDENCE-COMPLETE':
        raise ValueError(str(tick_check))
    recipe.update(colorbar_ticks=labels, colorbar_range=[lo, hi], color_qc=tick_check)

    detail = False
    if planar:
        aspect = np.ptp(points[:, 1]) / np.ptp(points[:, 0])
        detail = aspect < .12
        height = 52 + width * (.2 + aspect) if detail else min(200, 34 + width * aspect)
    elif locator:
        height = 148 if narrow else 126
    elif walls:
        height = 126 if narrow else 82
    else:
        height = 182 if narrow else 88
    if recipe['preset'] == 'slide-16x9':
        height = width * 9 / 16
    fig = Figure(figsize=(width / 25.4, height / 25.4), layout='constrained')
    axes = []

    def overview(cell):
        ax = fig.add_subplot(cell, projection='3d')
        ax.auto_scale_xyz(*points.T)
        ax.set_box_aspect(np.ptp(points, axis=0))
        ax.set_proj_type('ortho')
        ax.view_init(*recipe['camera'])
        # Fit the full projected domain inside the axes, including slender oblique ducts.
        from mpl_toolkits.mplot3d import proj3d
        x, y, _ = proj3d.proj_transform(*points.T, ax.get_proj())
        zoom = .94 * min(min(abs(ax.viewLim.intervalx)) / np.max(abs(x)),
                         min(abs(ax.viewLim.intervaly)) / np.max(abs(y)))
        ax.set_box_aspect(np.ptp(points, axis=0), zoom=zoom)
        ax.set_axis_off()
        return ax

    if locator:
        if narrow:
            gs = fig.add_gridspec(5, 2, height_ratios=[1.35, .7, .7, .1, 1.15])
            location, cuts = gs[0, :], [gs[1+i//2, i%2] for i in range(4)]
        else:
            gs = fig.add_gridspec(4, 3, width_ratios=[1.45, 1, 1], height_ratios=[1, 1, .1, 1])
            location, cuts = gs[:2, 0], [gs[i//2, 1+i%2] for i in range(4)]
        ax = overview(location)
        if edges is None:
            ax.scatter(*points.T, s=.6, alpha=.16, color='#264b65', depthshade=False, rasterized=True)
        else:
            ax.add_collection3d(Line3DCollection(edges, colors='#344e5f', linewidths=.6))
        for plane in planes:
            ax.add_collection3d(Poly3DCollection(plane, facecolor='#bc4c12', edgecolor='none',
                                                  antialiased=False, rasterized=True))
        ax.set_title('(a)  Section locations')
        curve = fig.add_subplot(gs[-1, :])
        curve.plot(positions, [m['area_mean'] for m in recipe['sections']], 'o-', color='#006c72')
        axis = 'xyz'[np.argmax(np.abs(recipe['sections'][0]['normal']))]
        curve.set_xticks(positions, [f'({chr(98+i)})' for i in range(len(positions))])
        curve.locator_params(axis='y', nbins=3)
        curve.set(xlabel=f'Section (increasing {axis})', ylabel='Speed (m/s)', title='(f)  Area-averaged speed')
        curve.grid(axis='y')
    elif walls:
        if narrow:
            gs = fig.add_gridspec(3, 1, height_ratios=[1.25, .08, 1])
            location, distribution = gs[0, 0], gs[-1, 0]
        else:
            gs = fig.add_gridspec(2, 2, height_ratios=[1, .06], width_ratios=[1.35, 1])
            location, distribution = gs[0, 0], gs[0, 1]
        # Threshold diagnostics retain each face value, including isolated exceedances.
        bounds = recipe['panel_ranges'][0]
        recipe['field_display'] = dict(display_only=True, panels=[
            dict(method='cell_constant', reason='wall_yplus_bands', raw_range=bounds, display_range=bounds)])
        if points.shape[1] == 2:
            from matplotlib.collections import LineCollection
            ax = fig.add_subplot(location)
            artist = LineCollection(panels[0][0], array=panels[0][1], cmap=config['colormap'], linewidths=2.4)
            artist.set_clim(lo, hi)
            ax.add_collection(artist)
            lo_xy, hi_xy = points.min(0), points.max(0)
            pad = np.maximum((hi_xy - lo_xy) * 0.06, 1e-6)
            ax.set(xlim=(lo_xy[0] - pad[0], hi_xy[0] + pad[0]), ylim=(lo_xy[1] - pad[1], hi_xy[1] + pad[1]),
                   aspect='equal', xlabel='x (m)', ylabel='y (m)', title='(a)  Wall distribution')
            ax.locator_params(axis='both', nbins=3)
            if lo_xy[1] >= -1e-9:
                ax.axhline(0.0, color='#667788', ls='--', lw=0.7)
        else:
            ax = overview(location)
            artist = Poly3DCollection(panels[0][0], array=panels[0][1], cmap=config['colormap'],
                                      linewidth=0, antialiased=False, rasterized=True)
            artist.set_clim(lo, hi)
            ax.add_collection3d(artist)
            ax.set_title('(a)  Wall distribution')
        axes.append(ax)
        hist = fig.add_subplot(distribution)
        bands = recipe['bands_pct']
        ranges = {'<1': '< 1', '1-5': '[1, 5)', '5-30': '[5, 30)', '30-300': '[30, 300)', '>=300': '≥ 300'}
        bars = hist.barh(list(ranges.values()), [bands[k] for k in ranges], color='#136e79', height=.68)
        for bar_patch in bars:
            value = bar_patch.get_width()
            label = '<0.1' if 0 < value < .1 else ('>99.9' if 99.9 < value < 100 else f'{value:.1f}')
            inside = value > 68
            hist.text(value + (-2 if inside else 2), bar_patch.get_y() + bar_patch.get_height()/2, label,
                      ha='right' if inside else 'left', va='center', color='white' if inside else '#182935')
        hist.set(xlabel='Wall faces (%)', xlim=(0, 100), ylabel='y⁺ interval', title='(b)  Face fractions')
        hist.set_xticks([0, 25, 50, 75, 100])
        hist.set_axisbelow(True)
        hist.grid(axis='x')
    elif detail:
        # Thin domains are hard to read at final size. Enlarge both ends without stretching either axis.
        gs = fig.add_gridspec(3, 2, height_ratios=[width * aspect + 3, width * .2, 3])
        cuts = [gs[0, :]]
    else:
        stacked = narrow and not planar
        rows, cols = (len(panels), 1) if stacked else (1, len(panels))
        gs = fig.add_gridspec(rows + 1, cols, height_ratios=[1] * rows + [3.2 * rows / (height - 24)])
        cuts = [gs[i//cols, i%cols] for i in range(len(panels))]

    if not walls:
        if planar:
            lower, upper = points[:, :2].min(0), points[:, :2].max(0)
            directions = 'xy'
        else:
            coords = np.concatenate([polys.reshape(-1, 2) for polys, _, _ in panels])
            lower, upper = coords.min(0), coords.max(0)
            axis = np.argmax(np.abs(recipe['sections'][0]['normal']))
            directions = 'xyz'.replace('xyz'[axis], '')
        fields, recipe['field_display'] = plane_fields([(p, v) for p, v, _ in panels], config, 'm')
        for i, (polys, _, title) in enumerate(panels):
            ax = fig.add_subplot(cuts[i])
            axes.append(ax)
            artist = fields[i].draw(ax, config['colormap'], lo, hi)
            shift = np.zeros(2)
            if locator:
                vertices = polys.reshape(-1, 2)
                shift = (vertices.min(0) + vertices.max(0) - lower - upper) / 2
            ax.set(xlim=(lower[0]+shift[0], upper[0]+shift[0]),
                   ylim=(lower[1]+shift[1], upper[1]+shift[1]), aspect='equal')
            ax.locator_params(axis='both', nbins=3)
            if not planar:
                ax.set_title(f'({chr(97 + i + int(locator))})  {title}')
            if locator:
                ax.set_axis_off()
            else:
                ax.set_xlabel(f'{directions[0]} (m)')
                if detail:
                    ax.set_yticks([])
                    span = upper[1] - lower[1]
                    ax.set_title(f'(a)  Full domain, height {span:.4g} m')
                    windows = [[lower[0], lower[0]+2*span], [upper[0]-2*span, upper[0]]]
                    recipe['detail_x_ranges_m'] = np.asarray(windows).tolist()
                    for index, (left, right) in enumerate(windows):
                        zoom = fig.add_subplot(gs[1, index])
                        axes.append(zoom)
                        sampling = {}
                        fields[i].draw(zoom, config['colormap'], lo, hi,
                                       window=(left, right, lower[1], upper[1]), detail_record=sampling)
                        if sampling:
                            recipe['field_display'].setdefault('detail_samples', []).append(sampling)
                        zoom.set(xlim=(left, right), ylim=(lower[1], upper[1]), aspect='equal',
                                 xticks=[], yticks=[], title=f'({chr(98+index)})  {left:.4g} to {right:.4g} m'.replace('-', '−'))
                elif i == 0 or narrow:
                    ax.set_ylabel(f'{directions[1]} (m)')
                else:
                    ax.tick_params(labelleft=False)

    bar_row = -2 if locator or (walls and narrow) else -1
    bar = fig.colorbar(artist, cax=fig.add_subplot(gs[bar_row, :]), orientation='horizontal')
    bar.set_ticks(ticks, labels=labels)
    bar.set_label('Wall y⁺ (1)' if walls else f'{recipe["source_field"].capitalize()} ({recipe["unit"]})')
    return publish(store, fig, recipe, producer='figure_render', field_axes=axes, publication=publication)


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


def _render_convergence_dashboard(store, publication, figure_id, preset, spec, receipt, source, **overrides):
    """Plot the terminal diagnostics of a regional solve without mixing units or hiding failed rows."""
    from matplotlib.figure import Figure

    audit = audit_run_flux(store, spec)
    obs = terminal_observation(store) or {}
    try:
        panels = _diagnostic_rows(spec, obs, audit)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
        return dict(status='unavailable', reason=str(exc), verdict=Verdict.UNKNOWN.value, image_rendered=False)
    recipe, available = prepare_figure_recipe(
        figure_id=figure_id, template='convergence_dashboard', backend='pyvista', preset=preset,
        source_field='terminal_diagnostics', unit='per_panel',
        panel_data=[[v for _, v in rows] for rows in panels], **overrides,
    )
    if recipe['resolved_backend'] == 'unavailable':
        return dict(status='unavailable', available_backends=available, image_rendered=False,
                    verdict=Verdict.UNKNOWN.value)
    recipe.update(source=source, case_sha256=receipt['cas_sha256'], solution_sha256=receipt['dat_sha256'],
                  frame='solver_SI', verdict_summary=audit.get('overall_verdict'), shared_colorbar_range=None,
                  panel_units=['1', 'K', '1'], panel_rows=panels)
    with print_style(preset, recipe['preset_spec']) as style:
        recipe['preset_spec'] = style
        pt = style['font_size_pt']
        heights = [max(5, len(rows) * 1.55) for rows in panels]
        height = (sum(heights) + 17) * pt / 72
        if height > 12:
            return dict(status='unavailable', reason='too_many_rows_for_page',
                        verdict=Verdict.UNKNOWN.value, image_rendered=False)
        fig = Figure(figsize=(style['width_mm'] / 25.4, height), layout='constrained')
        axes = fig.subplots(3, gridspec_kw={'height_ratios': heights})
        titles = ['(a)  Final scaled residuals', '(b)  Regional temperatures', '(c)  Conservation checks']
        for index, (ax, rows) in enumerate(zip(axes, panels, strict=True)):
            names, values = zip(*rows)
            y = np.arange(len(names))
            if index == 1:
                ax.plot(values, y, 'o', color='#00627b')
                ax.set_xlabel('Volume average (K)')
            else:
                # A zero is a measured result. Keep it on the axis without substituting an epsilon.
                nonzero = [v for v in values if v > 0]
                if nonzero and max(1., max(values)) / min(1., min(nonzero)) > 100:
                    if len(nonzero) == len(values):
                        ax.set_xscale('log')
                    else:
                        ax.set_xscale('symlog', linthresh=min(1., min(nonzero)))
                    from matplotlib.ticker import FuncFormatter, NullFormatter
                    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f'{x:.0e}' if x else '0'))
                    ax.xaxis.set_minor_formatter(NullFormatter())
                ax.axvline(1., ls='--', color='#505b64', lw=.8)
                for j, value in enumerate(values):
                    ax.plot(value, j, 'o' if value <= 1. else 'X',
                            color='#00547b' if value <= 1. else '#be3600')
                ax.set_xlabel('Residual / limit' if index == 0 else 'Absolute error / limit')
            ax.set_yticks(y, names)
            ax.set_ylim(len(names)-.5, -.5)
            ax.set_title(titles[index])
            ax.grid(axis='y', alpha=.6)
            ax.set_axisbelow(True)
        return publish(store, fig, recipe, producer='figure_render', publication=publication)
