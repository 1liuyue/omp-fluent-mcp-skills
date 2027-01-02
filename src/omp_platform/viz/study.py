"""Study plots use the same faces and scalar definitions as the numerical report."""
import math

import numpy as np
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from ..studies.study import digest
from .audit import check_colorbar_ticks
from .field_display import plane_fields
from .mpl_helpers import nice_colorbar_bounds, print_style
from .publication import diagnostic_grant, publish, stage_manifest


def _species_label(name):
    # Preserve arbitrary material identifiers, including case-sensitive custom mixtures.
    formulas = {s.lower(): s for s in ('H2O', 'O2', 'N2', 'CO2', 'H2', 'CH4', 'NH3')}
    return formulas[name.lower()].translate(str.maketrans('234', '₂₃₄')) if name.lower() in formulas else name


def _objective_label(obj, name):
    role = obj['role'].replace('_', ' ')
    if obj['metric'] == 'pressure_drop':
        reference = obj['reference'].replace('_', ' ')
        return f"Δp, {role} to {reference} ({obj['weighting']}-weighted)"
    if obj['metric'] == 'uniformity':
        return f"{_species_label(obj['species'])} uniformity at {role}"
    if obj['metric'] == 'mass_flow':
        return f"Mass flow at {role}, positive inward"
    return name.replace('_', ' ')


def _save(store, publication, entries, figure, key, rows, style, *, field_axes=(), **details):
    sources = {name: {k: r[k] for k in ('case_sha256', 'data_sha256', 'run_id')} for name, r in rows.items()}
    recipe = dict(figure_id=key, preset='sci-double-col', preset_spec=style, resolved_backend='matplotlib',
                  sources=sources, solution_sha256=digest([r['data_sha256'] for r in sources.values()]),
                  case_sha256=digest([r['case_sha256'] for r in sources.values()]), **details)
    result = publish(store, figure, recipe, producer='study', field_axes=field_axes,
                     publication=publication, study_entries=entries)
    if result['verdict'] != 'EVIDENCE-COMPLETE':
        raise ValueError(result.get('reason', 'study_plot_unverified'))
    return dict(image=result['image_path'], sha256=result['image_sha256'], pdf=result['pdf_path'],
                svg=result['svg_path'], recipe=result['recipe_path'], print_qc=result['print_qc'],
                field_display=result.get('field_display'))


def render(store, summary, panels, *, field_display='smooth', publication=None):
    if publication is None:
        from ..store._publication import Publication
        with Publication(store, 'study', 'study', grant_id=diagnostic_grant(store),
                         dependencies={'diagnostic': True}) as pub:
            figures = render(store, summary, panels, field_display=field_display, publication=pub)
            pub.commit()
            return figures
    entries = []
    with print_style('sci-double-col') as style:
        style['field_display'] = field_display
        figures = _render(store, publication, entries, summary, panels, style)
    requests = summary['study'].get('figures', [])
    if requests:
        figures.extend(_declared_figures(store, publication, entries, summary['points'], requests))
    stage_manifest(store, publication, entries, study=True)
    return figures


def _declared_figures(store, publication, entries, rows, requests):
    """Resolve frozen point names exclusively through verified member receipts."""
    from copy import deepcopy
    from ..ir.figure_intent import controlled_job, obligations, select_backend
    from .controlled import _bind
    from .offline import prepare
    from .execute import execute

    results = []
    qualified = {k: v for k, v in rows.items() if v["state"] == "qualified"}
    for key, item in obligations({"figures": requests}).items():
        job = deepcopy(item["job"])
        controlled_job(job, members=qualified)
        for name, observations in job["sources"].items():
            for raw in observations.values():
                raw["run"] = qualified[name]["run_id"]
        engine = select_backend(item)
        plan, inputs, style = prepare(job, store.run_dir.parent, backend=engine)
        sources = {}
        for rec in inputs.records:
            name = rec["ref"]["run_id"]
            row = qualified[name]
            if any(row[k] != rec[k] for k in ("case_sha256", "data_sha256")):
                raise ValueError("study_figure_source_mismatch")
            sources[name] = {k: row[k] for k in ("run_id", "case_sha256", "data_sha256")}
        receipt = {k: digest([r[field] for r in sources.values()])
                   for k, field in (("cas_sha256", "case_sha256"), ("dat_sha256", "data_sha256"))}
        outcome = execute(plan, publication.stage, key, backend=engine, publication=style,
                          inputs=inputs, document=item["job"])
        entry, result = _bind(store, publication, key, item, receipt, sources, outcome,
                              dict(sources=sources, preset=style["preset"], observations=inputs.records))
        entries.append(entry)
        extra = {}
        if "products" in entry:
            extra.update(products=[dict(product_id=p["product_id"],role=p["role"],caption=p["caption"])
                                   for p in entry["products"]], analysis_sha256=entry["analysis_sha256"])
        results.append(dict(image=result["image_path"], sha256=result["image_sha256"], pdf=result["pdf_path"], **extra,
                            svg=result["svg_path"], recipe=result["recipe_path"], print_qc=result["print_qc"],
                            field_display=result.get("field_display")))
    return results


def _render(store, publication, entries, summary, panels, style):
    width = style['width_mm'] / 25.4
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
            samples = [panels[k][name] for k in page]
            slices = [sample[:2] for sample in samples]
            if any(not v.size or not np.isfinite(v).all() or len(v) != len(p) for p, v in slices):
                raise ValueError('Incomplete study panel')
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
            cols = len(page) if len(page) <= 4 else 3
            nrows = math.ceil(len(page) / cols)
            height = min(92, 164 / cols + 12) * nrows + 18
            fig = Figure(figsize=(width, height / 25.4), layout='constrained')
            grid = fig.add_gridspec(nrows+1, cols, height_ratios=[1] * nrows + [3.4*nrows / (height - 28)])
            axs = []
            factor, unit = (1000, 'mm') if max(upper - lower) < 1 else (1, 'm')
            fields, display = plane_fields([([((p-center)@axes)*factor for p in polys], values)
                                            for polys, values in slices], style, unit,
                                            point_ids=[s[2] if len(s) > 2 else None for s in samples])
            for j, field in enumerate(fields):
                ax = fig.add_subplot(grid[j//cols, j%cols])
                axs.append(ax)
                artist = field.draw(ax, style['colormap'], lo, hi)
                ax.locator_params(axis='both', nbins=3)
                ax.set(xlim=(lower[0]*factor, upper[0]*factor), ylim=(lower[1]*factor, upper[1]*factor),
                       aspect='equal', xlabel=f'u ({unit})', title=f'({chr(97+j)})  {page[j]}')
                if j % cols == 0:
                    ax.set_ylabel(f'v ({unit})')
                else:
                    ax.tick_params(labelleft=False)
            bar = fig.colorbar(artist, cax=fig.add_subplot(grid[-1, :]), orientation='horizontal')
            bar.set_ticks(ticks, labels=labels)
            bar.set_label(f"{_species_label(obj['species'])} mass fraction at {obj['role']} (1)")
            suffix = '-cell' if style['field_display'] == 'cell' else ''
            figures.append(_save(store, publication, entries, fig, f'faces-{index}-{start}{suffix}', sources, style, field_axes=axs,
                                 center_m=center.tolist(), basis=axes.tolist(), objective=obj, color_qc=color_qc,
                                 face_objective=name, panel_ids=page,
                                 panel_ranges=[[float(x.min()), float(x.max())] for _, x in slices],
                                 shared_colorbar_range=[lo, hi], colorbar_ticks=labels, field_display=display))
        keys = list(definitions)
        for offset in range(0, len(keys), 4):
            group = keys[offset:offset+4]
            ncols = min(len(group), 2)
            nrows = math.ceil(len(group) / ncols)
            fig = Figure(figsize=(width, (56*nrows + 10)/25.4), layout='constrained')
            grid = fig.add_gridspec(nrows+1, ncols, height_ratios=[1]*nrows + [.12])
            legend = fig.add_subplot(grid[-1, :])
            legend.set_axis_off()
            markers = {False: ('o', '#006d77', 'Cold start'), True: ('D', '#bd511c', 'Warm start')}
            present = {bool(r['warm_from']) for r in sources.values()}
            handles = [Line2D([], [], marker=m, color=c, ls='none', label=label)
                       for warm, (m, c, label) in markers.items() if warm in present]
            handles.append(Line2D([], [], color='#273948', label='Observed iteration range'))
            legend.legend(handles=handles, loc='center', ncol=len(handles))
            for idx, name in enumerate(group):
                ax = fig.add_subplot(grid[idx//ncols, idx%ncols])
                for x, k in enumerate(page):
                    sample = rows[k]['objectives'][name]
                    marker, color, _ = markers[bool(rows[k]['warm_from'])]
                    history = [h['values'][name] for h in rows[k]['history']]
                    ax.plot(x, sample['value'], marker=marker, color=color, ms=5)
                    ax.vlines(x, min(history), max(history), color='#273948', lw=1.1, zorder=3)
                ax.set_xticks(range(len(page)), labels=page, rotation=35 if len(page) > 4 else 0)
                ax.set_xlim(-.5, len(page)-.5)
                ax.set_title(f'({chr(97+idx)})  {_objective_label(definitions[name], name)} ({sample["unit"]})')
                ax.locator_params(axis='y', nbins=4)
                ax.set_axisbelow(True)
                ax.grid(axis='y')
            figures.append(_save(store, publication, entries, fig, f'objectives-{offset}-{start}', sources, style, objectives=definitions,
                                 intervals='observed iteration range', measurements={k: rows[k]['history'] for k in page},
                                 objective_panels={name: {k: dict(value=rows[k]['objectives'][name]['value'],
                                     unit=rows[k]['objectives'][name]['unit'],
                                     minimum=min(row['values'][name] for row in rows[k]['history']),
                                     maximum=max(row['values'][name] for row in rows[k]['history']))
                                     for k in page} for name in group}))
    return figures
