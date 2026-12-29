"""Grid families and sensitivity: evaluate observations, never publish reports or execute Runs."""
from collections import defaultdict
from math import isfinite

from ..physics.scales import classify_gci_sequence, compute_gci, evaluate_gci_iteration_pairs
from ..verdicts import Verdict
from .study import Study, digest


def sensitivity(rows, name, design):
    """Rows are in intended coarse-to-fine order; never sort away a failed refinement."""
    result = dict(mode='sensitivity_only', verdict=Verdict.UNKNOWN.value, meets_limit=None)
    if len(rows)!=3 or any(r['state']!='qualified' for r in rows):
        return dict(result, reason='three_qualified_points_required')
    if not rows[0].get('comparison_key') or len({r.get('comparison_key') for r in rows}) != 1:
        return dict(result, reason='incompatible_physics_or_method')
    if any(r.get('local_refinement') for r in rows):
        return dict(result, reason='local_refinement_not_systematic')
    h = [r.get('h_m') for r in rows]
    if not all(type(x) in (float, int) and 0 < x < float('inf') for x in h):
        return dict(result, reason='unknown_mesh_scale')
    r21, r32 = h[1]/h[2], h[0]/h[1]
    metrics = [r.get('objectives', {}).get(name) for r in rows]
    if any(not isinstance(m, dict) or type(m.get('value')) not in (int, float) or not isfinite(m['value'])
           for m in metrics):
        return dict(result, reason='missing_objective')
    values = [m['value'] for m in metrics]
    result.update(r21=r21, r32=r32, h_m=h, values=values)
    result.update(sequence=classify_gci_sequence(values[0], values[1], values[2]))
    if min(r21,r32)<design.min_ratio:
        return dict(result, reason='insufficient_effective_refinement')
    if not all(m.get('iteration_ok') is True and type(m.get('iteration_range')) in (float, int)
               and 0 <= m['iteration_range'] < float('inf') for m in metrics):
        return dict(result, reason='iteration_not_established')
    pairs = evaluate_gci_iteration_pairs(
        values, [m['iteration_range'] for m in metrics], design.max_iteration_fraction,
        index_key='indices', allowed_key='allowed',
    )
    result['pairs'] = pairs
    if any(not p['resolved'] for p in pairs):
        return dict(result, reason='iteration_scatter_dominates_grid_change')
    try:
        grid = compute_gci(*values,r21,r32)
    except (OverflowError,ZeroDivisionError):
        return dict(result, reason='ill_conditioned_order')
    if grid['mode']=='gci_valid':
        limit = design.objectives[name].gci_limit_pct
        grid['meets_limit'] = grid['gci_fine_pct'] <= limit
        grid['medium_meets_limit'] = grid['gci_medium_pct'] <= limit
        # A revision can converge to identical values; it still has different sources.
        keys = ('run_id', 'comparison_key', 'source', 'mesh_sha256', 'case_sha256', 'data_sha256')
        grid['basis_sha256'] = digest([name, design.min_ratio, design.max_iteration_fraction, limit,
                                       metrics, [[r.get(k) for k in keys] for r in rows]])
    else:
        grid.pop('phi_ext_21',None)
    return {**result, **grid}


def comparison_windows(design, selected):
    """All intended adjacent triples, including an incomplete two-grid family."""
    groups = defaultdict(list)
    for point in design.points:
        if point.name in selected and not point.warm_from and not point.variant:
            groups[tuple(sorted(point.values.items()))].append(point)
    for variables, points in groups.items():
        if len(points) < 2:
            continue
        names = [p.name for p in sorted(points, key=lambda p: p.scale, reverse=True)]
        for i in range(max(1, len(names) - 2)):
            yield dict(variables), names[i:i+3], i + 3 < len(names)


def grids_match(rows, grids, definition, selection):
    """An old grid summary is not a certificate. Replay each criterion against this family."""
    from .adaptive import choose

    points = definition.get('points', {})
    if not points or not definition['plan'].get('objectives'):
        return False
    design = Study.model_validate(definition['plan'])
    if points.keys() != {p.name for p in design.points} or len({p['run_id'] for p in points.values()}) != len(points):
        return False
    if design.adaptive_mesh:
        if not selection or selection.get('state') != 'ready':
            return False
        scales = {p.name: p.scale for p in design.points}
        probes = selection.get('probes', {})
        if (choose(scales, probes, design.min_ratio) != selection or rows.keys() != set(selection['selected'])
                or any(not rows[k].get('mesh_sha256') or rows[k]['mesh_sha256'] != probes[k].get('mesh_sha256')
                       or rows[k].get('h_m') != probes[k]['h_m'] for k in rows)):
            return False
    elif selection is not None or rows.keys() != points.keys():
        return False
    for point in design.points:
        if point.name not in rows:
            continue
        row = rows[point.name]
        if (row.get('scale') != point.scale or row.get('variables') != point.values
                or row.get('objectives', {}).keys() != design.objectives.keys()):
            return False
    covered = set()
    windows = list(comparison_windows(design, rows))
    if len(windows) != len(grids):
        return False
    for (variables, names, _), grid in zip(windows, grids, strict=True):
        if (len(names) != 3 or grid.get('points') != names or grid.get('variables') != variables
                or grid.get('metrics', {}).keys() != design.objectives.keys()):
            return False
        triple = [rows[n] for n in names]
        if any(grid['metrics'][key] != sensitivity(triple, key, design) for key in design.objectives):
            return False
        covered.update(names)
    return covered == rows.keys()
