"""A study owns intent, never the state of its independent solver runs."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, TypeAdapter, model_validator

from .experiments import Sampling
from ..project.manager import init_project_run, verify_live_project
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.simulation_spec import _Strict, normalize_project


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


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


class Study(_Strict):
    schema_version: Literal[1]
    name: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,23}$')
    variables: dict[str, Variable]
    objectives: dict[str, Objective] = Field(min_length=1)
    points: list[Point] = Field(min_length=1, max_length=256)
    sampling: Sampling | None = None
    max_core_seconds: int = Field(gt=0)
    min_ratio: float = Field(default=1.3, gt=1)
    iteration_window: int = Field(default=3, ge=2)
    max_iteration_fraction: float = Field(default=.1, gt=0, lt=1)
    adaptive_mesh: bool = False
    first_height_limit_m: float | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def allowed(self):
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
        if spec['source']['kind'] != 'step':
            raise ValueError('systematic refinement requires CAD')
        mesh = spec['mesh']
        for key in ('min_size_m','max_size_m','first_height_m'):
            mesh[key] *= scale
        for local in mesh.get('refinements', []):
            local['size_m'] *= scale  # centers and physical support stay fixed
    if 'revision' in point:
        from .revisions import revise
        revise(spec, point['revision'])
    for role, fields in point['changes'].items():
        for key, value in fields.items():
            if key not in spec['boundaries'][role]:
                raise ValueError('design variable must already exist on the bound role')
            spec['boundaries'][role][key] = value
    return spec


def matrix(raw, design, baseline, manifest):
    base, _ = normalize_project(raw)
    if (base.get('schema_version') != 2 or not base.get('solution') or base['source']['kind']=='case_data'
            or any(not stage.get('monitor') for stage in base['solution']['stages'])):
        raise ValueError('study requires monitored cold-start v2 baseline')
    if design.sampling and base.get('mesh') and base['source']['kind']=='step':
        raise ValueError('screening requires a fixed registered mesh; use a separate grid study for STEP')
    if design.adaptive_mesh:
        if base['source']['kind'] != 'step' or not base.get('mesh'):
            raise ValueError('adaptive mesh requires STEP')
        if base['regime']['turbulent'] and design.first_height_limit_m is None:
            raise ValueError('freeze first_height_limit_m for turbulent mesh candidates')
    limits = base['resource_limits']
    if not limits.get('max_wall_seconds') or not limits.get('min_free_disk_gb'):
        raise ValueError('finite time and disk budgets required')
    for name, obj in design.objectives.items():
        ports = {role for role,bc in base['boundaries'].items() if bc['kind'].endswith(('inlet','outlet'))}
        if (not name.strip() or obj.role not in ports or (obj.metric=='pressure_drop') != (obj.reference is not None)
                or obj.reference is not None and (obj.reference not in ports or obj.reference==obj.role)
                or (obj.metric=='uniformity') != (obj.species is not None)
                or obj.species is not None and obj.species not in base['fluid'].get('species', [])
                or obj.metric=='temperature' and not base['physics']['energy']
                or obj.metric=='mass_flow' and obj.weighting!='mass'
                or (obj.measurement is None) != (obj.measurement_uncertainty is None)):
            raise ValueError('invalid objective: '+name)
    result = {}
    budget = 0
    plan = design.model_dump(exclude={'sampling'} if design.sampling is None else set())
    for p in design.points:
        changes = {}
        for key, v in design.variables.items():
            changes.setdefault(v.role, {})[v.field] = p.values[key]
        point = dict(baseline=baseline, manifest=manifest, changes=changes, scale=p.scale,
                     control=design.name, iteration_window=design.iteration_window,
                     objectives={k:v.model_dump() for k,v in design.objectives.items()})
        if p.warm_from:
            point['parent_id'] = result[p.warm_from]['run_id']
        effective, _ = normalize_project(apply_point(raw, point))
        if design.first_height_limit_m is not None:
            height = effective.get('mesh', {}).get('first_height_m')
            if not height or height > design.first_height_limit_m:
                raise ValueError('first layer exceeds frozen envelope: '+p.name)
        cost = limits['max_wall_seconds'] * limits['max_cores'] * (1 + int(bool(base.get('mesh') and not p.warm_from)))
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


def create(project, plan):
    project = Path(project).resolve(strict=True)
    definition = prepare(project,plan)
    points = definition['points']
    name = definition['plan']['name']
    target = project/'runs'/name
    store = RunStore(target)
    if not store.db_path.exists():
        init_project_run(project, decision='Study '+digest(definition), run_id=name)
        store.set_kv('study', definition)
    if load(store) != definition:
        raise ValueError('study is immutable; choose a new name')
    for point in points.values():
        if 'parent_id' not in point:
            materialize(store, point)
    return dict(status='ok', control=str(target), points={k:v['run_id'] for k,v in points.items()},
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


def load(control):
    checked(control)
    definition = control.get_kv('study')
    if (not definition or control.run_dir.name != definition['plan']['name']
            or control.get_run_meta(flush_projections=False)['decision'] != 'Study '+digest(definition)):
        raise ValueError('study definition mismatch')
    return definition


def materialize(control, point):
    runs = control.run_dir.parent
    child = RunStore(resolve_confined_path(runs/point['run_id'], [runs]))
    lineage = {}
    if 'parent_id' in point:
        parent = RunStore(resolve_confined_path(runs/point['parent_id'], [runs], must_exist=True))
        pair, _ = warm_parent(parent)
        point = dict(point, case_sha256=pair['cas_sha256'], data_sha256=pair['dat_sha256'])
        lineage = dict(from_parent=parent.run_dir.name, parent_checkpoint_rel='solve/final/final.dat.h5',
                       parent_checkpoint_sha256=pair['dat_sha256'])
    if not child.db_path.exists():
        init_project_run(runs.parent, decision='Design '+point['key'], run_id=child.run_dir.name,
                         study_point=point, **lineage)
    spec = checked(child)
    if (spec.get('study_point') != point or child.verify_spec_snapshot_integrity()['input_manifest_sha256'] != point['manifest']):
        raise ValueError('design point mismatch')
    return child


def validate_binding(store, point):
    runs = store.run_dir.parent
    control = RunStore(resolve_confined_path(runs/point['control'], [runs], must_exist=True))
    definition = load(control)
    planned = {k:v for k,v in point.items() if k not in ('case_sha256','data_sha256')}
    if point['run_id'] != store.run_dir.name or planned not in definition['points'].values():
        raise ValueError('design point mismatch')
    return control, definition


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
    runs = store.run_dir.parent
    parent = RunStore(resolve_confined_path(runs/point['parent_id'], [runs], must_exist=True))
    pair, original = warm_parent(parent)
    revision = point.get('revision', {})
    if (pair['cas_sha256'] != point['case_sha256'] or pair['dat_sha256'] != point['data_sha256']
            or original['study_point']['control'] != revision.get('control', point['control'])):
        raise ValueError('warm parent changed')
    if revision:
        from .revisions import verify_revision
        mesh_source = verify_revision(parent, original, spec, revision)
        if mesh_source:
            return mesh_source
        original = dict(original, solution=spec['solution'])
    for key in ('source','mesh','solution','bindings','regions','physics','fluid','regime','operating_point','tolerances'):
        if spec.get(key) != original.get(key):
            raise ValueError('warm start incompatible: '+key)
    case = resolve_confined_path(parent.run_dir/'solve/final/final.cas.h5', [parent.run_dir], must_exist=True)
    data = case.with_name('final.dat.h5')
    if sha256_file(case)!=pair['cas_sha256'] or sha256_file(data)!=pair['dat_sha256'] or validate_pair(case,data,spec)!=pair['pair']:
        raise ValueError('warm pair layout or digest mismatch')
    return case, dict(kind='case_data', dimension=pair['pair']['dimension'], coord_unit='m',
                      **{k: spec['source'][k] for k in ('planar_depth_m', 'reference_depth_m', 'integral_scale') if k in spec['source']},
                      sha256=pair['cas_sha256'], data_sha256=pair['dat_sha256'], cell_count=pair['pair']['cell_count'],
                      prior_conditions={original['bindings'][r]['zone']:v for r,v in original['boundaries'].items()})
