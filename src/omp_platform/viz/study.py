"""Study plots use the same faces and scalar definitions as the numerical report."""
import json
import math

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import PolyCollection
from matplotlib.figure import Figure

from ..security.paths import atomic_write_text, resolve_confined_path
from ..study import digest
from .audit import check_text_bbox_collisions, check_colorbar_ticks
from .mpl_helpers import collect_text_bboxes, nice_colorbar_bounds
from .render_worker import execute_render_worker


def _save(store, figure, key, rows, **details):
    FigureCanvasAgg(figure)
    boxes, size = collect_text_bboxes(figure)
    qc = check_text_bbox_collisions(boxes, canvas_size=size)
    if qc['verdict']!='EVIDENCE-COMPLETE':
        raise ValueError(str(qc))
    sources = {name:{k:r[k] for k in ('case_sha256','data_sha256','run_id')} for name,r in rows.items()}
    recipe = dict(sources=sources, text_qc=qc, solution_sha256=digest([r['data_sha256'] for r in sources.values()]),
                  case_sha256=digest([r['case_sha256'] for r in sources.values()]), **details)
    path = resolve_confined_path(store.run_dir/f'result/figures/{key}.recipe.json',[store.run_dir])
    atomic_write_text(path,json.dumps(recipe,indent=2,allow_nan=False))
    store.register_artifact(path=path, role='figure_recipe', producer='study')

    def draw(_, target):
        figure.savefig(target, dpi=160)
        figure.savefig(target.with_suffix('.pdf'))

    result = execute_render_worker(store.run_dir,figure_id=key,render_callable=draw)
    if result['verdict']!='EVIDENCE-COMPLETE':
        raise ValueError(result.get('reason','study_plot_unverified'))
    return dict(image=result['image_path'],sha256=result['image_sha256'])


def render(store, summary, panels):
    rows = {k:r for k,r in summary['points'].items() if r['state']=='qualified'}
    if not rows:
        return []
    figures = []
    definitions = summary['study']['objectives']
    names = sorted(rows, key=lambda n:(bool(rows[n]['warm_from']),-rows[n]['scale']))
    for start in range(0,len(names),6):
        page = names[start:start+6]
        sources = {k:rows[k] for k in page}
        for index, (name,obj) in enumerate(definitions.items()):
            if obj['metric']!='uniformity' or not panels:
                continue
            slices = [panels[k][name] for k in page]
            points = np.concatenate([p for polygons,_ in slices for p in polygons])
            if points.shape[1]!=3:
                continue
            # Keep orientation independent of meshing density and panel order, even on square ports.
            center = points.mean(0)
            _,s,basis = np.linalg.svd(points-center,full_matrices=False)
            if s[2]>1e-6*s[0]:
                continue  # never flatten a curved outlet
            normal = basis[-1]
            normal *= np.sign(normal[np.argmax(abs(normal).round(10))])
            u = np.eye(3)[np.argmin(abs(normal).round(10))]
            u -= normal*(u@normal)
            u /= np.linalg.norm(u)
            axes = np.column_stack([u,np.cross(normal,u)])
            coordinates = (points-center)@axes
            center += axes@((coordinates.max(0)+coordinates.min(0))/2)
            projected = (points-center)@axes
            lower,upper = projected.min(0),projected.max(0)
            true_range = (min(float(x.min()) for _,x in slices),max(float(x.max()) for _,x in slices))
            lo,hi,ticks,labels = nice_colorbar_bounds(min(0.,true_range[0]),max(1.,true_range[1]))
            color_qc = check_colorbar_ticks(ticks,labels,true_range=true_range)
            if color_qc['verdict']!='EVIDENCE-COMPLETE':
                raise ValueError(str(color_qc))
            fig = Figure(figsize=(3.1*len(page)+1.2,3.7),layout='constrained')
            axs = fig.subplots(1,len(page),squeeze=False,sharex=True,sharey=True)[0]
            for j,(ax,(polygons,values)) in enumerate(zip(axs,slices,strict=True)):
                artist = PolyCollection([(p-center)@axes for p in polygons],array=values,cmap='viridis',edgecolors='none',antialiased=False)
                artist.set_clim(lo,hi)
                ax.add_collection(artist)
                ax.locator_params(axis='both',nbins=3)
                ax.tick_params(labelsize=9)
                ax.set(xlim=(lower[0],upper[0]),ylim=(lower[1],upper[1]),aspect='equal',xlabel='u (m)',
                       title=f'({chr(97+j)}) {page[j]}')
            axs[0].set_ylabel('v (m)')
            bar = fig.colorbar(artist,ax=axs.tolist(),orientation='horizontal',shrink=.8,aspect=35)
            bar.set_ticks(ticks,labels=labels)
            bar.set_label(f"{obj['role']}  |  {obj['species']} mass fraction (1)")
            figures.append(_save(store,fig,f'faces-{index}-{start}',sources,center_m=center.tolist(),
                                 basis=axes.tolist(),objective=obj,color_qc=color_qc,shared_colorbar_range=[lo,hi]))
        keys = list(definitions)
        for offset in range(0,len(keys),4):
            group = keys[offset:offset+4]
            ncols = min(len(group),2)
            nrows = math.ceil(len(group)/ncols)
            fig = Figure(figsize=(max(5.,1.2*len(page))*ncols,3*nrows),layout='constrained')
            if any(sources[k]['warm_from'] for k in page):
                fig.suptitle('Cold start (teal)   /   Warm start (orange)     |     Lines: iteration range',fontsize=10)
            for idx,name in enumerate(group):
                ax = fig.add_subplot(nrows,ncols,idx+1)
                data = [rows[k]['objectives'][name] for k in page]
                for x,k in enumerate(page):
                    sample = data[x]
                    ax.scatter(x,sample['value'],color='#007f80' if not rows[k]['warm_from'] else '#c25719',s=48)
                    history = [h['values'][name] for h in rows[k]['history']]
                    ax.vlines(x,min(history),max(history),color='#274154',lw=1.5)
                ax.set_xticks(range(len(page)),labels=page,rotation=18)
                ax.set_xlim(-.5,len(page)-.5)
                ax.set_title(f'({chr(97+idx)}) {name}  ({data[0]["unit"]})')
                ax.ticklabel_format(axis='y',useOffset=False)
                ax.grid(axis='y',alpha=.25)
            figures.append(_save(store,fig,f'objectives-{offset}-{start}',sources,objectives=definitions,
                                 intervals='observed iteration range', measurements={k:rows[k]['history'] for k in page}))
    return figures
