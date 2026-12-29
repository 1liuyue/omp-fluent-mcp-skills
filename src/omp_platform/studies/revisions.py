"""One bounded feedback round or a separate factorial experiment on a committed mesh."""
from copy import deepcopy
from itertools import combinations, product
from typing import Literal

from pydantic import Field

from ..meshing.binding import selected_mesh
from ..project.manager import init_project_run
from ..store import RunStore
from ..store._lineage import pending_member
from .study import Study, _control, _control_store, checked, digest, load, materialize, validate_member
from ..tx.simulation_spec import _Strict


class Feedback(_Strict):
    name: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,23}$')
    iterations: int = Field(gt=0)
    seconds: int = Field(gt=0)
    family: int = Field(default=0, ge=0)


class Models(_Strict):
    name: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,23}$')
    point: str
    turbulence: list[Literal['sst-k-omega','k-epsilon-realizable']] = Field(min_length=1, max_length=2)
    schmidt: list[float] = Field(default_factory=list, max_length=32)
    max_core_seconds: int = Field(gt=0)


def revise(spec, revision):
    if revision['kind']=='feedback':
        spec['resources']['max_wall_seconds'] = revision['seconds']
        spec['solution']['stages'][-1]['iterations'] = revision['iterations']
        return
    physics = spec['physics']
    physics.update(turbulence=revision['turbulence'])
    physics.pop('enhanced_wall', None)
    if revision['schmidt'] is not None:
        physics['turbulent_schmidt'] = revision['schmidt']
    if physics['turbulence']=='k-epsilon-realizable':
        physics['enhanced_wall'] = True
        old, new = 'omega', 'epsilon'
    else:
        old, new = 'epsilon', 'omega'
    solution = spec['solution']
    for stage in solution['stages']:
        if 'baseline_discretization' in revision:
            stage['discretization'] = dict(revision['baseline_discretization'])
        for fields in ((stage.get('monitor') or {}).get('residual_limits',{}),
                       (stage.get('monitor') or {}).get('residual_sources',{}), stage.get('discretization',{}),
                       stage.get('equations',{}), solution.get('residual_criteria',{})):
            if old in fields:
                fields[new] = fields.pop(old)


def _remaining(definition, limits):
    reserved = sum(p['reserved_core_seconds'] for p in definition['points'].values())
    if definition['plan'].get('adaptive_mesh'):
        # Once three meshes commit, the remaining candidates cannot be admitted to solve.
        reserved -= (len(definition['points'])-3)*limits['max_cores']*limits['max_wall_seconds']
    return definition['plan']['max_core_seconds'] - reserved


def _payload(old, name, revision, cost):
    point = deepcopy(old)
    point.pop('run_id')
    point.pop('key')
    for key, tol in revision.get('tolerances', {}).items():
        objective = point['objectives'][key]
        objective['iteration_abs_tol'] = min(objective['iteration_abs_tol'], tol)
    point.update(revision=revision, control=name, parent_id=old['run_id'], reserved_core_seconds=cost)
    return point


def validate_revision(owner, original, definition, limits):
    """Check recorded source roles and reservations without regenerating a historical report."""
    info = definition['revision']
    kind, options = info['kind'], info['options']
    plan = definition['plan']
    if (kind not in ('feedback', 'models') or info['definition_sha256'] != digest(original)
            or options['name'] != plan['name']):
        raise ValueError('changed parent study')
    if kind == 'feedback':
        if owner.get_kv('feedback_allocation') != digest(definition):
            raise ValueError('continuation not reserved')
        budget = _remaining(original, limits)
    else:
        budget = options['max_core_seconds']
        variants = list(product(options['turbulence'], options.get('schmidt') or [None]))
        if len(variants) != len(definition['points']) or len(set(variants)) != len(variants):
            raise ValueError('model roster mismatch')
    expected = dict(original['plan'], name=options['name'], adaptive_mesh=False, points=plan['points'],
                    max_core_seconds=budget)
    expected.pop('sampling', None)
    if plan != expected:
        raise ValueError('revision plan mismatch')
    for i, request in enumerate(plan['points']):
        name = request['name']
        point = definition['points'][name]
        revision = point['revision']
        source = original['points'][revision['source']]
        seconds = revision['seconds']
        cost = point['reserved_core_seconds']
        if ('parent_id' in source or request.get('warm_from') is not None
                or any(info[k] != revision[k] for k in ('control', 'kind', 'definition_sha256'))
                or type(seconds) is not int or not 0 < seconds <= limits['max_wall_seconds']
                or cost % seconds or cost > seconds * limits['max_cores']
                or point != dict(_payload(source, plan['name'], revision, cost), key=point['key'], run_id=point['run_id'])):
            raise ValueError('revision source or budget mismatch')
        if kind == 'feedback':
            if (revision['source'] != name or seconds != options['seconds']
                    or revision['iterations'] != options['iterations'] or request.get('variant') is not None):
                raise ValueError('feedback source mismatch')
        elif (revision['source'] != options['point'] or name != f'case-{i:02d}' or request.get('variant') != name
              or (revision['turbulence'], revision['schmidt']) != variants[i]):
            raise ValueError('model source mismatch')


def verify_revision(parent, original, spec, revision):
    point = spec['study_point']
    if (point['revision'] != revision or point['parent_id'] != parent.run_dir.name
            or revision['control'] != original['study_point']['control']):
        raise ValueError('changed revision source')
    owner = _control_store(parent.run_dir.parent, revision['control'])
    source = load(owner)
    if (owner.has_unresolved_transactions() or digest(source) != revision['definition_sha256']
            or source['points'].get(revision['source']) != original['study_point']):
        raise ValueError('changed parent study')
    if parent.has_unresolved_transactions() or (parent.get_recovery_state() or {}).get('halted'):
        raise ValueError('parent halted or unresolved')
    expected = deepcopy(original)
    expected['resources'] = expected.pop('resource_limits')
    revise(expected, revision)
    expected['resource_limits'] = expected.pop('resources')
    if any(expected[key]!=spec.get(key) for key in expected if key!='study_point'):
        raise ValueError('unplanned change in derived specification')
    if revision['kind']=='models':
        if 'mesh' in original:
            path, source = selected_mesh(parent, original)
        else:
            from ..security import resolve_confined_path
            source = original['source']
            path = resolve_confined_path(owner.run_dir.parent.parent/source['rel_path'],
                                         [owner.run_dir.parent.parent/'inputs'],must_exist=True)
        if source['sha256']!=revision['mesh_sha256']:
            raise ValueError('comparison mesh changed')
        return path, source
    child_control = _control_store(parent.run_dir.parent, point['control'])
    if owner.get_kv('feedback_allocation') != digest(load(child_control)):
        raise ValueError('continuation not reserved')
    return None


def _feedback(control, definition, summary, cfg):
    if cfg.family >= len(summary['grids']):
        raise ValueError('unknown grid family')
    family = summary['grids'][cfg.family]
    targets = family['feedback']['continue']
    if not targets:
        raise ValueError('no resolvable iteration scatter')
    limits = checked(control)['resource_limits']
    if definition['plan'].get('adaptive_mesh') and summary['mesh_selection']['state'] != 'ready':
        raise ValueError('grid selection incomplete')
    budget = _remaining(definition, limits)
    jobs = []
    for name, tolerances in targets.items():
        row = summary['points'][name]
        spec = validate_member(control, definition['points'][name], RunStore(control.run_dir.parent / row['run_id']))
        sol = spec['solution']
        stage = sol['stages'][-1]
        if (len(sol['stages'])!=1 or sol.get('initial_relaxation') or stage['monitor']['recovery']
                or cfg.seconds>limits['max_wall_seconds'] or cfg.iterations + row['stages'][-1]['completed']>stage['iterations']):
            raise ValueError('single stable stage and sufficient remaining iteration/time budget required')
        jobs.append((name, name, dict(seconds=cfg.seconds, iterations=cfg.iterations, tolerances=tolerances,
                                      parent_iteration=row['stages'][-1]['last']['iter'])))
    return jobs, budget


def _models(control, definition, summary, cfg):
    row = summary['points'][cfg.point]
    if row['state']!='qualified' or 'parent_id' in definition['points'][cfg.point]:
        raise ValueError('qualified cold point required')
    spec = validate_member(control, definition['points'][cfg.point], RunStore(control.run_dir.parent / row['run_id']))
    if (not spec['regime']['turbulent'] or (spec['source']['kind']!='mesh' and 'mesh' not in spec)
            or bool(cfg.schmidt)!=bool(spec['fluid'].get('species')) or any(v<=0 for v in cfg.schmidt)):
        raise ValueError('expected turbulent mesh and explicit positive Schmidt values for mixtures only')
    stages = spec['solution']['stages']
    if len(stages)!=1:
        raise ValueError('model contrasts require a single frozen numerical stage')
    schemes = {**row['discretization'], **stages[0]['discretization']}
    if not {'k','mom'} <= schemes.keys() or not {'omega','epsilon'}.intersection(schemes) or any(
            v not in ('second-order-upwind','second-order') for v in schemes.values()):
        raise ValueError('a verified second-order reference is required')
    combinations_ = list(product(cfg.turbulence, cfg.schmidt or [None]))
    if len(set(combinations_))!=len(combinations_) or len(combinations_)<2:
        raise ValueError('at least two distinct variants required; no duplicates')
    jobs = [(f'case-{index:02d}',cfg.point,dict(turbulence=model,schmidt=sct,
             baseline_discretization=schemes,
             seconds=spec['resource_limits']['max_wall_seconds'],mesh_sha256=row.get('mesh_sha256', spec['source']['sha256'])))
            for index,(model,sct) in enumerate(combinations_)]
    return jobs, cfg.max_core_seconds


def derive(control, definition, kind, options):
    from .study_report import report
    frozen, _ = _control(control, original=True, required=True)
    if digest(frozen) != digest(definition):
        raise ValueError('study definition mismatch')
    definition = frozen
    if control.has_unresolved_transactions() or (control.get_recovery_state() or {}).get('halted'):
        raise ValueError('original resolved study required')
    if kind not in ('feedback','models'):
        raise ValueError('unknown revision kind')
    cfg = (Feedback if kind=='feedback' else Models).model_validate(options)
    summary = report(control, definition)
    jobs, budget = (_feedback if kind=='feedback' else _models)(control,definition,summary,cfg)
    plan = dict(definition['plan'], name=cfg.name, adaptive_mesh=False, points=[], max_core_seconds=budget)
    plan.pop('sampling',None)
    info = dict(kind=kind,control=control.run_dir.name,definition_sha256=digest(definition))
    points = {}
    for name, source, changes in jobs:
        row = summary['points'][source]
        old = definition['points'][source]
        if row['state']!='qualified' or 'parent_id' in old:
            raise ValueError('qualified cold point required')
        revision = dict(info,source=source,**changes)
        values = dict(name=name,values=row['variables'],scale=row['scale'])
        if kind=='models':
            values['variant'] = name
        plan['points'].append(values)
        point = _payload(old, cfg.name, revision, changes['seconds'] * row['resources']['signature']['cores'])
        key = digest([point,row['case_sha256'],row['data_sha256'],options])
        point.update(key=key,run_id=f'{cfg.name}-{name}-{key[:12]}')
        points[name] = point
    cost = sum(p['reserved_core_seconds'] for p in points.values())
    if cost>budget:
        raise ValueError(f'insufficient remaining budget: need {cost}, available {budget} core seconds')
    Study.model_validate(plan)
    derived = dict(plan=plan,points=points,revision=dict(info,options=options))
    key = digest(derived)
    store = RunStore(control.run_dir.parent/cfg.name)
    pending = pending_member(store)
    if store.db_path.exists() and digest(store.get_kv('study') if pending else load(store)) != key:
        raise ValueError('study name already in use')
    if kind=='feedback':
        control.reserve_feedback(key)
    if not store.db_path.exists() or pending:
        init_project_run(control.run_dir.parent.parent, decision='Study '+key, run_id=cfg.name,
                         task_parent=control.run_dir, relationship='study_revision', study_definition=derived)
    for point in points.values():
        materialize(store,point)
    return dict(status='ok',control=str(store.run_dir),reserved_core_seconds=cost,available_core_seconds=budget,points=points)


def compare_controls(control, other):
    from .study_report import report
    if control.run_dir.parent!=other.run_dir.parent or control.run_dir==other.run_dir:
        raise ValueError('expected distinct controls in the same project')
    rows, excluded = {}, {}
    source = None
    for store in (control,other):
        definition = load(store)
        if definition.get('revision',{}).get('kind')!='models':
            raise ValueError('model study required')
        summary = report(store,definition)
        for name,row in summary['points'].items():
            point = definition['points'][name]
            parent = point['parent_id']
            if source is not None and parent!=source:
                raise ValueError('different reference runs')
            source = parent
            label = store.run_dir.name+'/'+name
            if row['state']=='qualified':
                rows[label]=row
            else:
                excluded[label] = row.get('reason') or row['state']
    pairs = contrasts(rows)
    return dict(status='ok' if pairs else 'incomplete', parent=source, excluded=excluded,
                points=rows, contrasts=pairs,physical_qualified=False)


def contrasts(rows):
    result = []
    for (a,x),(b,y) in combinations(rows.items(),2):
        if any(r['state']!='qualified' for r in (x,y)):
            continue
        changes = [key for key in ('turbulence','schmidt') if x['variant'][key]!=y['variant'][key]]
        if len(changes)!=1 or x['contrast_key']!=y['contrast_key']:
            continue
        values = {}
        for name,u in x['objectives'].items():
            v = y['objectives'][name]
            delta = v['value']-u['value']
            scatter = u['iteration_range']+v['iteration_range']
            values[name] = dict(delta=delta, unit=u['unit'], combined_range=scatter,
                                exceeds_iteration_scatter=abs(delta)>scatter)
        result.append(dict(reference=a,comparison=b,factor=changes[0],objectives=values))
    return result
