"""Render only committed, hash-verified fields. Coordinates are in the solver frame (m)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from omp_platform.post.cff_reader import read_cff_face_field_merged, extract_wall_yplus_stats
from omp_platform.post.sections import cell_grid, geometry, section
from omp_platform.post.solve_evidence import verified_solution
from omp_platform.security import atomic_write_text
from omp_platform.verdicts import Verdict
from .audit import check_colorbar_ticks, check_text_bbox_collisions
from .mpl_helpers import nice_colorbar_bounds, collect_text_bboxes
from .renderer import render_figure_contract
from .render_worker import execute_render_worker


def render_solution(store, figure_id, template, preset):
    try:
        import pyvista
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib.collections import PolyCollection
        from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    except ImportError as exc:
        return {'status':'unavailable', 'reason':str(exc), 'verdict':Verdict.UNKNOWN.value}
    receipt, source = verified_solution(store, verify_fields=True)
    root = store.run_dir / 'solve/final'
    case, data = root / 'final.cas.h5', root / 'final.dat.h5'
    spec = store.verify_spec_snapshot_integrity()['spec']
    panels, positions, measures, planes = [], [], [], []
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
        bands = extract_wall_yplus_stats(case, data)['overall']['bands_pct']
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
                panels.append((uv[cut.regular_faces], cut.cell_data[field], f'{"xyz"[axis]} = {origin[axis]:.3g} m'))
        else:
            raise ValueError('Unsupported verified-field template')
    arrays = [v for _,v,_ in panels]
    if any(not v.size or not np.isfinite(v).all() for v in arrays):
        raise ValueError('Incomplete field coverage')
    res = render_figure_contract(store.run_dir, figure_id=figure_id, template=template, backend='pyvista',
                                 preset=preset, source_field=field, unit=unit, panel_data=arrays)
    if res['status'] != 'recipe_ready':
        return res
    recipe_path = Path(res['recipe_path'])
    recipe = json.loads(recipe_path.read_bytes())
    recipe.update(source=source, case_sha256=receipt['cas_sha256'], solution_sha256=receipt['dat_sha256'],
                  frame='solver_SI', sections=measures, bands_pct=bands, camera=[28, -65], vtk=pyvista.vtk_version_info[:3])
    lo, hi, ticks, labels = nice_colorbar_bounds(*recipe['shared_colorbar_range'])
    tick_check = check_colorbar_ticks(ticks, labels, true_range=tuple(recipe['shared_colorbar_range']))
    if tick_check['verdict'] != 'EVIDENCE-COMPLETE':
        raise ValueError(str(tick_check))
    recipe.update(colorbar_ticks=labels, colorbar_range=[lo,hi])
    config = recipe['preset_spec']
    width = config['width_mm']/25.4
    fig = Figure(figsize=(width, width*(.85 if locator else .54 if walls else .4)), layout='constrained')
    FigureCanvasAgg(fig)
    axes = []
    if locator:
        gs = fig.add_gridspec(3, 3, width_ratios=[1.35,1,1])
        ax = fig.add_subplot(gs[:2,0],projection='3d')
        ax.scatter(*points.T, s=1.2, alpha=.35, color='#274e70', depthshade=False)
        for plane in planes:
            ax.add_collection3d(Poly3DCollection(plane, facecolor='#db5f0b', edgecolor='#db5f0b', linewidth=.2))
        ax.set_title('Section locations',fontsize=9)
        ax.set_box_aspect(np.ptp(points, axis=0))
        ax.view_init(28,-65)
        ax.set_axis_off()
        curve = fig.add_subplot(gs[2,:])
        curve.plot(positions,[m['area_mean'] for m in measures], 'o-', color='#137581')
        curve.set(xlabel='Position (m)',ylabel='Mean (m/s)')
        curve.tick_params(labelsize=7)
    if walls:
        ax = fig.add_subplot(121, projection='3d')
        artist = Poly3DCollection(panels[0][0], array=arrays[0], cmap=config['colormap'], linewidth=0)
        ax.add_collection3d(artist)
        ax.auto_scale_xyz(*points.T)
        ax.set_box_aspect(np.ptp(points, axis=0))
        ax.view_init(28,-65)
        ax.set_axis_off()
        ax.set_title('Wall y+', fontsize=9)
        axes.append(ax)
        hist = fig.add_subplot(122)
        hist.barh(list(bands),list(bands.values()),color='#197b82')
        hist.set(xlabel='Wall faces (%)',xlim=(0,100))
        hist.tick_params(labelsize=7)
    else:
        for i,(polys,values,title) in enumerate(panels):
            ax = fig.add_subplot(gs[i//2,1+i%2]) if locator else fig.add_subplot(1, len(panels), i+1)
            axes.append(ax)
            artist = PolyCollection(polys,array=values,cmap=config['colormap'],edgecolors='face',linewidth=.12)
            artist.set_clim(lo,hi)
            ax.add_collection(artist)
            ax.autoscale_view(tight=True)
            ax.set_aspect('equal')
            ax.set_title(f'({chr(97+i)}) {title}',fontsize=9)
            ax.tick_params(labelsize=7)
            if locator:
                ax.set_axis_off()
            elif template == 'contour_2d':
                ax.set(xlabel='x (m)', xlim=(points[:,0].min(),points[:,0].max()))
                if np.ptp(points[:,1]) < .12*np.ptp(points[:,0]):
                    ax.set_yticks([])
                    ax.set_title(f'Full domain  |  height {np.ptp(points[:,1]):.4g} m',fontsize=9)
    artist.set_clim(lo,hi)
    bar = fig.colorbar(artist, ax=axes, orientation='horizontal', fraction=.14, pad=.12, aspect=32)
    bar.set_ticks(ticks, labels=labels)
    bar.ax.tick_params(labelsize=7)
    bar.set_label(f'{field.capitalize()} ({unit})',fontsize=9)
    boxes,size = collect_text_bboxes(fig)
    qc = check_text_bbox_collisions(boxes,canvas_size=size)
    if qc['verdict'] != 'EVIDENCE-COMPLETE':
        raise ValueError(str(qc))
    recipe['text_qc'] = qc
    atomic_write_text(recipe_path, json.dumps(recipe,indent=2,allow_nan=False))
    def draw(_, path):
        fig.savefig(path, dpi=config['dpi'])
        fig.savefig(path.with_suffix('.pdf'))
    store.register_artifact(path=recipe_path,role='figure_recipe',producer='figure_render')
    return execute_render_worker(store.run_dir, figure_id=figure_id, render_callable=draw)
