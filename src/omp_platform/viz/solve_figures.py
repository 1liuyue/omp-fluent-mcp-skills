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


def render_solution(store, figure_id, template, preset, **overrides):
    try:
        import pyvista
        import matplotlib
        import pymupdf
    except ImportError as exc:
        return {'status':'unavailable', 'reason':str(exc), 'verdict':Verdict.UNKNOWN.value}
    receipt, source = verified_solution(store, verify_fields=True)
    root = store.run_dir / 'solve/final'
    case, data = root / 'final.cas.h5', root / 'final.dat.h5'
    spec = store.verify_spec_snapshot_integrity()['spec']
    if template == 'convergence_dashboard':
        return _render_convergence_dashboard(store, figure_id, preset, spec, receipt, source, **overrides)
    panels, positions, measures, planes = [], [], [], []
    edges = None
    field, unit = 'speed', 'm/s'
    bands = None
    locator = template == 'geometry_locator_sections'
    walls = template == 'boundary_layer_yplus_panel'
    if walls:
        points, faces, zones, _ = geometry(case)
        yplus = read_cff_face_field_merged(data, 'SV_WALL_YPLUS')['values']
        ids = np.concatenate([np.arange(len(faces))[zones[spec['bindings'][r]['zone']]]
                              for r, bc in spec['boundaries'].items() if bc['kind']=='wall'])
        panels.append(([points[faces[i]] for i in ids], yplus[ids], 'Wall distance'))
        wall_stats = extract_wall_yplus_stats(case, data)
        bound_walls = {spec['bindings'][r]['zone'] for r, bc in spec['boundaries'].items() if bc['kind']=='wall'}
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
                outline = grid.extract_feature_edges(feature_angle=40, manifold_edges=False)
                if outline.n_lines:
                    edges = outline.points[outline.lines.reshape(-1, 3)[:, 1:]]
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
                  frame='solver_SI', sections=measures, bands_pct=bands, camera=[28, -65],
                  vtk=pyvista.vtk_version_info[:3])
    with print_style(preset, recipe['preset_spec']) as style:
        recipe['preset_spec'] = style
        return _draw_solution(store, recipe, points, panels, planes, positions, edges)


def _draw_solution(store, recipe, points, panels, planes, positions, edges):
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
        curve.set_xticks(positions)
        curve.locator_params(axis='y', nbins=3)
        curve.set(xlabel='Position (m)', ylabel='Speed (m/s)', title='(f)  Area-averaged speed')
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
        hist.barh(list(ranges.values()), [bands[k] for k in ranges], color='#136e79', height=.68)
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
                        fields[i].draw(zoom, config['colormap'], lo, hi)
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
    return publish(store, fig, recipe, producer='figure_render', field_axes=axes)


def _render_convergence_dashboard(store, figure_id, preset, spec, receipt, source, **overrides):
    """Render a verified 3-panel convergence & conservation summary for v2 or v3 (regional_solve) runs."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    audit = audit_run_flux(store, spec)
    obs = terminal_observation(store) or {}
    stages = obs.get('stages') or []
    last_values = ((stages[-1].get('last') or {}).get('values') if stages else {}) or {}
    criteria = (spec.get('solution') or {}).get('residual_criteria') or {}
    res_keys = [k for k in criteria if k in last_values] or sorted(last_values)
    res_vals = [max(float(last_values[k]), 1e-16) for k in res_keys]
    res_lims = [float(criteria.get(k, 1e-3)) for k in res_keys]

    matrix = audit.get('matrix') or []
    bal_labels = [str(row.get('metric', f'm{i}')) for i, row in enumerate(matrix)]
    bal_obs = [max(float(row.get('observed', 0.0)), 1e-16) for row in matrix]
    bal_tol = [max(float(row.get('tolerance', 1e-3)), 1e-16) for row in matrix]
    bal_ratios = [o / t for o, t in zip(bal_obs, bal_tol)]

    regions = (audit.get('regions') or {})
    observables = (audit.get('observables') or {})
    metric_items = []
    if regions:
        for role, row in sorted(regions.items()):
            if 'volume_average_k' in row:
                metric_items.append((f'{role} T (K)', float(row['volume_average_k'])))
    if not metric_items:
        for k, v in sorted(observables.items())[:6]:
            if isinstance(v, (int, float)) and np.isfinite(v):
                metric_items.append((str(k), float(v)))

    panel_arrays = [
        np.asarray(res_vals or [1e-6], dtype=float),
        np.asarray([v for _, v in metric_items] or [0.0], dtype=float),
        np.asarray(bal_ratios or [1e-6], dtype=float),
    ]
    recipe, available = prepare_figure_recipe(
        figure_id=figure_id,
        template='convergence_dashboard',
        backend='pyvista',
        preset=preset,
        source_field='residuals_and_conservation',
        unit='1',
        panel_data=panel_arrays,
        **overrides,
    )
    if recipe['resolved_backend'] == 'unavailable':
        return dict(status='unavailable', available_backends=available, image_rendered=False,
                    verdict=Verdict.UNKNOWN.value)
    recipe.update(
        source=source,
        case_sha256=receipt['cas_sha256'],
        solution_sha256=receipt['dat_sha256'],
        frame='solver_SI',
        verdict_summary=audit.get('overall_verdict'),
    )
    with print_style(preset, recipe['preset_spec']) as style:
        recipe['preset_spec'] = style
        width_in = style['width_mm'] / 25.4
        font_pt = float(style['font_size_pt'])
        fig, axes = plt.subplots(3, 1, figsize=(width_in, max(5.4, width_in * 1.05)), constrained_layout=True)
        ax0, ax1, ax2 = axes

        def _short_label(text: str, limit: int = 24) -> str:
            return text if len(text) <= limit else text[: limit - 1] + '…'

        from matplotlib.ticker import FuncFormatter, LogLocator, NullFormatter

        def _fmt_log(val, _pos):
            if val <= 0:
                return '0'
            exp = int(round(np.log10(val)))
            return f'1e{exp}'

        if res_keys:
            y = np.arange(len(res_keys))
            ax0.barh(y, res_vals, color='#0f766e', height=0.58, label='Final')
            ax0.scatter(res_lims, y, color='#dc2626', marker='|', s=110, linewidths=1.8, zorder=5, label='Limit')
            ax0.set_xscale('log')
            ax0.xaxis.set_major_locator(LogLocator(base=10.0, numticks=5))
            ax0.xaxis.set_major_formatter(FuncFormatter(_fmt_log))
            ax0.xaxis.set_minor_formatter(NullFormatter())
            ax0.set_yticks(y, [_short_label(k) for k in res_keys])
            ax0.legend(fontsize=font_pt, loc='lower right', frameon=True)
        ax0.set(xlabel='Scaled residual', title='(a) Final equation residuals')
        ax0.grid(axis='x', alpha=0.25)

        if metric_items:
            labels_m = [_short_label(k) for k, _ in metric_items[:6]]
            vals_m = [v for _, v in metric_items[:6]]
            y1 = np.arange(len(labels_m))
            ax1.barh(y1, vals_m, color='#0284c7', height=0.56)
            ax1.set_yticks(y1, labels_m)
        ax1.set(xlabel='Observed value (SI)', title='(b) Key regional / boundary observables')
        ax1.grid(axis='x', alpha=0.25)

        if bal_labels:
            shown = min(6, len(bal_labels))
            y2 = np.arange(shown)
            colors = ['#15803d' if r <= 1.0 else '#b91c1c' for r in bal_ratios[:shown]]
            ax2.barh(y2, bal_ratios[:shown], color=colors, height=0.56)
            ax2.axvline(1.0, color='#b91c1c', linestyle='--', linewidth=1.1)
            ax2.set_xscale('log')
            ax2.xaxis.set_major_locator(LogLocator(base=10.0, numticks=5))
            ax2.xaxis.set_major_formatter(FuncFormatter(_fmt_log))
            ax2.xaxis.set_minor_formatter(NullFormatter())
            ax2.set_yticks(y2, [_short_label(k) for k in bal_labels[:shown]])
        ax2.set(xlabel='Observed / Tolerance (pass <= 1)', title='(c) Conservation balance margin')
        ax2.grid(axis='x', alpha=0.25)

        return publish(store, fig, recipe, producer='figure_render', field_axes=[])
