"""A study owns intent, never the state of its independent solver runs."""
from omp_platform.jobs.supervision import resource_limits
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Literal

from pydantic import Field, TypeAdapter, model_validator

from .experiments import Sampling
from .members import member_identity
from ..project.manager import init_project_run, verify_live_project
from ..security import resolve_confined_path
from ..spec_identity import canonical_digest
from ..store import RunStore, sha256_file
from ..store._lineage import pending_member
from ..tx.spec_fields import _Strict
from ..ir import compile_case_graph


def digest(value):
    return canonical_digest(value)


class Variable(_Strict):
    role: str
    field: Literal['velocity_m_s', 'mass_flow_kg_s', 'heat_flux_w_m2', 'temperature_k']
    minimum: float
    maximum: float


class Objective(_Strict):
    metric: Literal['pressure_drop', 'uniformity', 'mass_flow', 'temperature']
    role: str
    reference: str | None = None
    species: str | None = None
    weighting: Literal['area', 'mass']
    iteration_abs_tol: float = Field(gt=0)
    gci_limit_pct: float = Field(gt=0)
    measurement: float | None = None
    measurement_uncertainty: float | None = Field(default=None, ge=0)


class Point(_Strict):
    name: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,23}$')
    values: dict[str, float]
    scale: float = Field(gt=0)
    warm_from: str | None = None
    variant: str | None = Field(default=None, exclude_if=lambda v: v is None)


class EngineeringMetric(_Strict):
    metric: Literal['hydraulic_power', 'flow_fraction', 'thermal_resistance']
    objectives: list[str] = Field(min_length=2)
    heat_role: str | None = None

    def check(self, definitions):
        if len(set(self.objectives)) != len(self.objectives) or set(self.objectives) - definitions.keys():
            raise ValueError('unknown_or_duplicate_objective')
        inputs = [definitions[name] for name in self.objectives]
        metrics = [o.metric for o in inputs]
        if self.metric == 'thermal_resistance':
            if metrics != ['temperature', 'temperature'] or not self.heat_role:
                raise ValueError('temperature_pair_and_heat_role_required')
        elif self.heat_role:
            raise ValueError('unexpected_heat_role')
        elif self.metric == 'hydraulic_power':
            if metrics != ['pressure_drop', 'mass_flow'] or inputs[0].role != inputs[1].role:
                raise ValueError('pressure_and_inlet_flow_required')
        elif set(metrics) != {'mass_flow'} or len({o.role for o in inputs}) != len(inputs):
            raise ValueError('distinct_outlet_flows_required')


class Study(_Strict):
    schema_version: Literal[1]
    name: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,23}$')
    variables: dict[str, Variable]
    objectives: dict[str, Objective] = Field(min_length=1)
    points: list[Point] = Field(min_length=1, max_length=256)
    engineering: dict[str, EngineeringMetric] = Field(default_factory=dict, exclude_if=lambda x: not x)
    figures: list[dict] = Field(default_factory=list, exclude_if=lambda x: not x)
    sampling: Sampling | None = None
    max_core_seconds: int = Field(gt=0)
    min_ratio: float = Field(default=1.3, gt=1)
    iteration_window: int = Field(default=3, ge=2)
    max_iteration_fraction: float = Field(default=.1, gt=0, lt=1)
    adaptive_mesh: bool = False
    first_height_limit_m: float | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def allowed(self):
        for definition in self.engineering.values():
            definition.check(self.objectives)
        if self.figures:
            from ..ir.figure_intent import backend_policy, controlled_job, obligations
            for item in obligations({"figures": self.figures}).values():
                if (set(item) - {"figure_id", "job", "backend", "backend_order"} or not isinstance(item.get("job"), dict)
                        or item.get("backend", "auto") not in ("auto", "paraview", "pyvista")):
                    raise ValueError("invalid_study_figure")
                backend_policy(item)
                controlled_job(item["job"], members=[p.name for p in self.points])
        if self.sampling and self.adaptive_mesh:
            raise ValueError('separate grid qualification from parameter screening')
        if len({(v.role, v.field) for v in self.variables.values()}) != len(self.variables):
            raise ValueError('duplicate control')
        known, seen = {}, set()
        for p in self.points:
            if p.name in known or p.values.keys() != self.variables.keys():
                raise ValueError('duplicate point or incomplete variables')
            if any(not v.minimum <= p.values[k] <= v.maximum for k,v in self.variables.items()):
                raise ValueError('outside design envelope')
            key = (p.scale, tuple(sorted(p.values.items())), p.variant)
            if key in seen:
                raise ValueError('duplicate design')
            if p.warm_from is not None:
                parent = known.get(p.warm_from)
                if not parent or parent.scale != p.scale or parent.warm_from is not None:
                    raise ValueError('warm start requires an earlier cold point on the same mesh')
            known[p.name] = p
            seen.add(key)
        if self.adaptive_mesh and (len(known) < 3 or any(
                p.warm_from or p.values != self.points[0].values for p in self.points)):
            raise ValueError('adaptive mesh requires at least three cold scales at fixed conditions')
        return self


def apply_point(raw, point):
    spec = deepcopy(raw)
    scale = point['scale']
    if scale != 1:
        if spec['source']['kind'] != 'cad':
            raise ValueError('systematic refinement requires CAD')
        mesh = spec['mesh_intent']['recipe']
        for key in ('min_size_m','max_size_m','first_height_m'):
            mesh[key] *= scale
        for local in mesh.get('refinements', []):
            local['size_m'] *= scale  # centers and physical support stay fixed
    if 'revision' in point:
        from .revisions import revise
        revise(spec, point['revision'])
    for role, fields in point['changes'].items():
        for key, value in fields.items():
            if key not in spec['boundaries'][role].get('values', {}):
                raise ValueError('design variable must already exist on the bound role')
            spec['boundaries'][role]['values'][key] = value
    return spec


def _changes(variables, values):
    if variables.keys() != values.keys():
        raise ValueError('incomplete study variables')
    result = {}
    for key, variable in variables.items():
        result.setdefault(variable['role'], {})[variable['field']] = values[key]
    return result


def _reservation(spec, warm):
    limits = spec['resources']
    from math import ceil
    return ceil(limits['wall_time_s'] * limits['cores'] * (1 + int(bool(spec.get('mesh_intent') and not warm))))


def matrix(raw, design, baseline, manifest):
    base = compile_case_graph(raw)["spec"]
    if not base.get("execution") or base["source"]["kind"] == "case_data" or not base["observations"]:
        raise ValueError("study requires a cold-start graph with observations")
    if design.sampling and (base.get('mesh_intent') or {}).get('recipe') and base['source']['kind']=='cad':
        raise ValueError('screening requires a fixed registered mesh; use a separate grid study for STEP')
    if design.adaptive_mesh:
        if base['source']['kind'] != 'cad' or not (base.get('mesh_intent') or {}).get('recipe'):
            raise ValueError('adaptive mesh requires STEP')
        if base['physics']['turbulence'] != 'laminar' and design.first_height_limit_m is None:
            raise ValueError('freeze first_height_limit_m for turbulent mesh candidates')
    for name, obj in design.objectives.items():
        ports = {role for role,bc in base['boundaries'].items() if bc['kind'].endswith(('inlet','outlet'))}
        if (not name.strip() or obj.role not in ports or (obj.metric=='pressure_drop') != (obj.reference is not None)
                or obj.reference is not None and (obj.reference not in ports or obj.reference==obj.role)
                or (obj.metric=='uniformity') != (obj.species is not None)
                or obj.species is not None and obj.species not in base['physics']['species']['components']
                or obj.metric=='temperature' and not base['physics']['thermal']['enabled']
                or obj.metric=='mass_flow' and obj.weighting!='mass'
                or (obj.measurement is None) != (obj.measurement_uncertainty is None)):
            raise ValueError('invalid objective: '+name)
    result = {}
    budget = 0
    plan = design.model_dump(exclude={'sampling'} if design.sampling is None else set())
    for p in design.points:
        changes = _changes(plan['variables'], p.values)
        point = dict(baseline=baseline, manifest=manifest, changes=changes, scale=p.scale,
                     control=design.name, iteration_window=design.iteration_window,
                     objectives={k:v.model_dump() for k,v in design.objectives.items()})
        if p.warm_from:
            point['parent_id'] = result[p.warm_from]['run_id']
        effective = compile_case_graph(apply_point(raw, point))["spec"]
        if design.first_height_limit_m is not None:
            height = effective.get('mesh_intent', {}).get('recipe', {}).get('first_height_m')
            if not height or height > design.first_height_limit_m:
                raise ValueError('first layer exceeds frozen envelope: '+p.name)
        cost = _reservation(base, p.warm_from)
        budget += cost
        key = digest([baseline, manifest, effective, point, plan])
        point.update(key=key, run_id=f'{design.name}-{p.name}-{key[:12]}', reserved_core_seconds=cost)
        result[p.name] = point
    if budget > design.max_core_seconds:
        raise ValueError(f'study budget exceeded: {budget} core seconds reserved')
    return result


def checked(store):
    integrity = store.verify_spec_snapshot_integrity()
    verify_live_project(store, integrity)
    return integrity['spec']


def _control_store(runs, name):
    if not isinstance(name, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,23}', name):
        raise ValueError('invalid study name')
    return RunStore(resolve_confined_path(runs / name, [runs.parent]))


def create(project, plan):
    project = Path(project).resolve(strict=True)
    if not isinstance(plan, dict):
        raise ValueError('study plan must be an object')
    name = plan.get('name')
    store = _control_store(project / 'runs', name)
    if not store.db_path.exists() or pending_member(store):
        definition = prepare(project, plan)
        init_project_run(project, decision='Study '+digest(definition), run_id=name, relationship='study',
                         study_core_seconds=definition['plan']['max_core_seconds'], study_definition=definition)
        if digest(load(store)) != digest(definition):
            raise ValueError('study definition mismatch')
    else:
        # Compare the request, not a new compiler's idea of the old point snapshots.
        definition = load(store)
        if plan.get('sampling') is not None:
            if 'points' in plan:
                raise ValueError('choose explicit points or sampling, not both')
            plan = dict(plan, points=definition['plan']['points'])
        design = Study.model_validate(plan)
        request = design.model_dump(exclude={'sampling'} if design.sampling is None else set())
        if 'revision' in definition or digest(request) != digest(definition['plan']):
            raise ValueError('study is immutable; choose a new name')
    points = definition['points']
    for point in points.values():
        if 'parent_id' not in point:
            materialize(store, point)
    return dict(status='ok', control=str(store.run_dir), points={k:v['run_id'] for k,v in points.items()},
                reserved_core_seconds=sum(p['reserved_core_seconds'] for p in points.values()))


def prepare(project, plan):
    audit = None
    if not isinstance(plan,dict):
        raise ValueError('study plan must be an object')
    if plan.get('sampling') is not None:
        if 'points' in plan:
            raise ValueError('choose explicit points or sampling, not both')
        sampler = Sampling.model_validate(plan['sampling'])
        variables = TypeAdapter(dict[str,Variable]).validate_python(plan['variables'])
        objectives = TypeAdapter(dict[str,Objective]).validate_python(plan['objectives'])
        generated, audit = sampler.generate(variables,objectives)
        plan = dict(plan,points=generated)
    design = Study.model_validate(plan)
    if any(p.variant for p in design.points):
        raise ValueError('use study models for physics variants')
    baseline = project/'project.json'
    manifest = sha256_file(project/'inputs/input_manifest.json')
    source = baseline.read_bytes()
    points = matrix(json.loads(source), design, sha256(source).hexdigest(), manifest)
    definition = dict(plan=design.model_dump(), points=points)
    if audit is not None:
        definition['sampling_audit'] = audit
    else:
        del definition['plan']['sampling']
    return definition


def _birth(view, decision, *, required=False):
    anchor = view.verify_spec_snapshot_integrity()
    verify_live_project(view, anchor)
    meta = view.get_run_meta()
    with view._connect() as db:
        row = db.execute("SELECT detail_json FROM events WHERE action='init_run' ORDER BY seq LIMIT 1").fetchone()
    if (meta['decision'] != decision or not row or json.loads(row[0]).get('decision') != decision
            or meta['run_id'] != view.run_dir.name):
        raise ValueError('study birth mismatch')
    return anchor, member_identity(view, anchor, required=required), meta


def _require_child(child, owner, relationship):
    # Legacy studies can only be replayed with their own pre-lineage points.
    if not child['lineage_sha256'] and not owner['lineage_sha256']:
        return
    if (not owner['lineage_sha256'] or child['relationship'] != relationship
            or child['parent_sha256'] != owner['lineage_sha256'] or child['parent_run_id'] != owner['run_id']
            or any(child[k] != owner[k] for k in ('task_id', 'study_id', 'study_core_seconds', 'budget'))):
        raise ValueError('study lineage mismatch')


def _ordered_points(definition, anchor):
    plan, points = definition['plan'], definition['points']
    ordered = {}
    reserved = 0
    for request in plan['points']:
        name = request['name']
        point = points[name]
        cost = point['reserved_core_seconds']
        if (name in ordered or not re.fullmatch(r'[a-z][a-z0-9_-]{0,23}', name)
                or not re.fullmatch('[0-9a-f]{64}', point['key'])
                or point['run_id'] != f"{plan['name']}-{name}-{point['key'][:12]}"
                or point['control'] != plan['name'] or point['baseline'] != anchor['spec_sha256']
                or point['manifest'] != anchor['input_manifest_sha256'] or point['scale'] != request['scale']
                or point['iteration_window'] != plan['iteration_window']
                or point['changes'] != _changes(plan['variables'], request['values'])
                or 'case_sha256' in point or 'data_sha256' in point or type(cost) is not int or cost <= 0):
            raise ValueError('study point mismatch')
        if 'revision' not in definition:
            parent = request.get('warm_from')
            expected = ordered[parent]['run_id'] if parent is not None else None
            if (point['objectives'] != plan['objectives'] or request.get('variant') is not None
                    or cost != _reservation(anchor['spec'], parent) or 'revision' in point
                    or ('parent_id' in point) != (parent is not None) or point.get('parent_id') != expected
                    or parent is not None and ('parent_id' in ordered[parent] or ordered[parent]['scale'] != point['scale'])):
                raise ValueError('study parent mismatch')
        reserved += cost
        ordered[name] = point
    if not ordered or points.keys() != ordered.keys() or reserved > plan['max_core_seconds']:
        raise ValueError('study membership or budget mismatch')
    return ordered


def _control(control, *, original=False, required=False):
    with control.read_snapshot() as view:
        definition = view.get_kv('study')
        if not isinstance(definition, dict):
            raise ValueError('study definition mismatch')
        anchor, pin, meta = _birth(view, 'Study ' + digest(definition), required=required)
    try:
        plan = definition['plan']
        if (control.run_dir.name != plan['name'] or 'study_point' in anchor['spec']
                or meta['parent_run_id'] is not None or meta['parent_checkpoint_sha256'] is not None):
            raise ValueError('study definition mismatch')
        definition['points'] = _ordered_points(definition, anchor)
        if 'revision' in definition:
            if original:
                raise ValueError('original study required')
            from .revisions import validate_revision
            revision = definition['revision']
            owner = _control_store(control.run_dir.parent, revision['control'])
            parent, origin = _control(owner, original=True)
            _require_child(pin, origin, 'study_revision')
            validate_revision(owner, parent, definition, resource_limits(anchor['spec']))
        elif pin['lineage_sha256'] and (pin['relationship'] != 'study' or pin['study_id'] != pin['member_id']
                                        or pin['study_core_seconds'] != plan['max_core_seconds']):
            raise ValueError('study lineage mismatch')
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError('study definition mismatch') from exc
    return definition, pin


def load(control):
    return _control(control)[0]


def _planned(definition, point):
    for planned in definition['points'].values():
        if planned['run_id'] == point.get('run_id') and digest(planned) == digest(point):
            return planned
    raise ValueError('design point mismatch')


def _check_seed(definition, point, case, data):
    if 'revision' in point:
        payload = {k: v for k, v in point.items() if k not in ('key', 'run_id')}
        if point['key'] != digest([payload, case, data, definition['revision']['options']]):
            raise ValueError('changed revision seed')


def _read_point(control, definition, owner, point, store):
    if store.run_dir != control.run_dir.parent / point['run_id']:
        raise ValueError('study point path mismatch')
    # Evidence replay can supply detached RunFacts. Recheck its pin against the current ledger.
    ledger = store if isinstance(store, RunStore) else RunStore(store.run_dir)
    with ledger.read_snapshot() as view:
        anchor, pin, meta = _birth(view, 'Design ' + point['key'])
        dependency = (view.get_kv('task_lineage') or {}).get('checkpoint_dependency')
    if ledger is not store and anchor['snapshot_file_sha256'] != store.get_kv('spec_snapshot_sha256'):
        raise ValueError('study snapshot changed')
    _require_child(pin, owner, 'design_point')
    spec = anchor['spec']
    bound = spec.get('study_point')
    if (not isinstance(bound, dict) or anchor['spec_sha256'] != point['baseline']
            or anchor['input_manifest_sha256'] != point['manifest']
            or meta['parent_run_id'] != point.get('parent_id')
            or meta['parent_checkpoint_sha256'] != bound.get('data_sha256')
            or pin['lineage_sha256'] and (pin['point_id'] != pin['member_id']
                                         or pin['point_core_seconds'] != point['reserved_core_seconds'])):
        raise ValueError('design point mismatch')
    if 'parent_id' in point:
        if not all(isinstance(bound.get(k), str) and re.fullmatch('[0-9a-f]{64}', bound[k])
                   for k in ('case_sha256', 'data_sha256')):
            raise ValueError('warm parent hashes missing')
        if dependency is not None and dependency != dict(run_id=point['parent_id'], rel_path='solve/final/final.dat.h5',
                                                        sha256=bound['data_sha256']):
            raise ValueError('warm parent changed')
        _check_seed(definition, point, bound['case_sha256'], bound['data_sha256'])
        point = dict(point, case_sha256=bound['case_sha256'], data_sha256=bound['data_sha256'])
    if digest(bound) != digest(point):
        raise ValueError('design point mismatch')
    return spec


def _parent(control, definition, owner, point):
    if revision := point.get('revision'):
        control = _control_store(control.run_dir.parent, revision['control'])
        definition, owner = _control(control, original=True)
    parent = RunStore(control.run_dir.parent / point['parent_id'])
    source = next(p for p in definition['points'].values() if p['run_id'] == point['parent_id'])
    _read_point(control, definition, owner, source, parent)
    return parent


def _member(control, point, store, *, required=False, source=False):
    definition, owner = _control(control, required=required)
    planned = _planned(definition, point)
    spec = _read_point(control, definition, owner, planned, store)
    seed = None
    if 'parent_id' in planned:
        parent = _parent(control, definition, owner, planned)
        if source:
            pair, original = warm_parent(parent)
            seed = parent, pair, original
        else:
            # Membership needs the published pair, not another read of the full fields.
            from ..post.solve_evidence import verified_solution
            pair, _ = verified_solution(parent, verify_fields=False)
        bound = spec['study_point']
        if pair['cas_sha256'] != bound['case_sha256'] or pair['dat_sha256'] != bound['data_sha256']:
            raise ValueError('warm parent changed')
    return definition, spec, seed


def validate_member(control, point, store):
    """Return only an existing, verified point's frozen spec. Never enroll or publish."""
    return _member(control, point, store)[1]


def materialize(control, point):
    definition, owner = _control(control, required=True)
    planned = point = _planned(definition, point)
    runs = control.run_dir.parent
    child = RunStore(resolve_confined_path(runs/point['run_id'], [runs]))
    lineage = {}
    if 'parent_id' in point:
        parent = _parent(control, definition, owner, point)
        pair, _ = warm_parent(parent)
        _check_seed(definition, point, pair['cas_sha256'], pair['dat_sha256'])
        point = dict(point, case_sha256=pair['cas_sha256'], data_sha256=pair['dat_sha256'])
        lineage = dict(from_parent=parent.run_dir.name, parent_checkpoint_rel='solve/final/final.dat.h5',
                       parent_checkpoint_sha256=pair['dat_sha256'])
    if not child.db_path.exists() or pending_member(child):
        init_project_run(runs.parent, decision='Design '+point['key'], run_id=child.run_dir.name,
                         study_point=point, **lineage)
    if _read_point(control, definition, owner, planned, child)['study_point'] != point:
        raise ValueError('design point mismatch')
    return child


def _binding(store, point, *, required=False, source=False):
    control = _control_store(store.run_dir.parent, point['control'])
    planned = {k:v for k,v in point.items() if k not in ('case_sha256','data_sha256')}
    definition, spec, seed = _member(control, planned, store, required=required, source=source)
    if digest(point) != digest(spec['study_point']):
        raise ValueError('design point mismatch')
    return control, definition, spec, seed


def validate_binding(store, point):
    control, definition, _, _ = _binding(store, point)
    return control, definition


def require_point(store, point, layer):
    from .adaptive import require_candidate
    control, definition, _, _ = _binding(store, point, required=True)
    require_candidate(control, definition, point, layer)


def warm_parent(parent):
    from ..post.solve_evidence import verified_solution, evidence_check
    spec = checked(parent)
    if (spec.get('study_point', {}).get('parent_id') or (parent.get_kv('solve_job') or {}).get('state') != 'completed'
            or evidence_check(parent,spec)['verdict'] != 'EVIDENCE-COMPLETE'):
        raise ValueError('verified cold parent required')
    receipt, _ = verified_solution(parent, verify_fields=True)
    return receipt, spec


def warm_source(store, spec):
    from ..post.cff_pair import validate_pair
    point = spec['study_point']
    _, _, frozen, seed = _binding(store, point, source=True)
    if seed is None or frozen != spec:
        raise ValueError('warm parent changed')
    parent, pair, original = seed
    revision = point.get('revision', {})
    if revision:
        from .revisions import verify_revision
        mesh_source = verify_revision(parent, original, spec, revision)
        if mesh_source:
            return mesh_source
        original = dict(original, execution=spec['execution'])
    for key in ('source','mesh_intent','execution','topology','physics','materials','acceptance','observations'):
        if spec.get(key) != original.get(key):
            raise ValueError('warm start incompatible: '+key)
    case = resolve_confined_path(parent.run_dir/'solve/final/final.cas.h5', [parent.run_dir], must_exist=True)
    data = case.with_name('final.dat.h5')
    if sha256_file(case)!=pair['cas_sha256'] or sha256_file(data)!=pair['dat_sha256'] or validate_pair(case,data,spec)!=pair['pair']:
        raise ValueError('warm pair layout or digest mismatch')
    return case, dict(kind='case_data', dimension=pair['pair']['dimension'], coord_unit='m',
                      **{k: spec['source'][k] for k in ('planar_depth_m', 'reference_depth_m', 'integral_scale') if k in spec['source']},
                      sha256=pair['cas_sha256'], data_sha256=pair['dat_sha256'], cell_count=pair['pair']['cell_count'],
                      prior_conditions={v['zone']:dict(v['values'], kind=v['kind']) for v in original['expanded_boundaries'].values()})
