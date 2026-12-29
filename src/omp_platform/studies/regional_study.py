"""Cold-start v3 regional parameter study using independent project Run branches.

Supports boundary/mass-flow/temperature/pressure conditions, source power density
and thermal contact resistance. Never warm-starts across design points and never
writes into project.json after a point is materialized.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from ..post.facts import read_assessment_facts
from ..post.outcomes import study_assessment
from ..project import ProjectError, init_project, init_project_run, register_input_file
from ..project.manager import _manifest_digest
from ..security import atomic_write_text, resolve_confined_path
from ..spec_identity import canonical_digest
from ..store import RunStore, sha256_file
from ..tx.permissions import compute_required_actions
from ..tx.simulation_spec import _Strict, normalize_project
from ..tx.spec_compiler import _unique_fields
from ..tx.udf import source_definition
from ..verdicts import Verdict
from .members import member_assessment, member_identity

FIELDS = {'velocity_m_s', 'mass_flow_kg_s', 'temperature_k', 'heat_flux_w_m2', 'gauge_pressure',
          'power_density_w_m3', 'contact_resistance_m2_k_w'}


class RegionalParameter(_Strict):
    group: Literal['boundaries', 'sources', 'interfaces']
    role: str
    field: str
    minimum: float
    maximum: float

    @model_validator(mode='after')
    def bounds(self):
        if self.field not in FIELDS or not math.isfinite(self.minimum) or not math.isfinite(self.maximum) or self.minimum > self.maximum:
            raise ValueError('Invalid regional parameter envelope: ' + self.field)
        return self


class RegionalPoint(_Strict):
    name: str = Field(pattern='^[a-z][a-z0-9_-]{0,31}$')
    values: dict[str, float]
    metric_targets: dict[str, tuple[float, float]] = Field(default_factory=dict)
    mesh_derivation: dict[str, Any] | None = None

    @model_validator(mode='after')
    def positive_metric_tolerance(self):
        if any(not isinstance(a, (int, float)) or not isinstance(r, (int, float)) or min(a, r) < 0 or not (a or r)
               or not math.isfinite(a) or not math.isfinite(r) for a, r in self.metric_targets.values()):
            raise ValueError('Invalid target tolerance')
        if self.mesh_derivation is not None and 'mesh' in self.mesh_derivation:
            raise ValueError('regional mesh_derivation carries provenance only and cannot embed inline mesh recipes')
        return self


class RegionalStudyPlan(_Strict):
    name: str = Field(pattern='^[a-z][a-z0-9_-]{0,31}$')
    parameters: dict[str, RegionalParameter] = Field(min_length=1, max_length=16)
    points: list[RegionalPoint] = Field(min_length=2, max_length=256)
    gci_metric: str | None = None
    gci_limit_pct: float = Field(default=5.0, gt=0)

    @model_validator(mode='after')
    def unique(self):
        if len({p.name for p in self.points}) != len(self.points):
            raise ValueError('Duplicate regional study point')
        for point in self.points:
            if point.values.keys() != self.parameters.keys():
                raise ValueError('Incomplete parameter point: ' + point.name)
            for key, value in point.values.items():
                if not self.parameters[key].minimum <= value <= self.parameters[key].maximum:
                    raise ValueError('Out-of-envelope parameter: ' + key)
        return self


def _inputs(project, observe=None):
    try:
        return _manifest_digest(project, observe=observe)
    except ProjectError as exc:
        raise ValueError('regional_input_drift') from exc


def _check_control(origin):
    control = Path(origin['project_dir'])
    if (sha256_file(control / 'project.json') != origin['spec_sha256']
            or sha256_file(Path(origin['request'])) != origin['request_sha256']
            or _inputs(control) != origin['input_manifest_sha256']):
        raise ValueError('regional_control_changed')


def study_from_plan(project_dir, plan_path):
    project = Path(project_dir).resolve(strict=True)
    path = Path(plan_path).resolve(strict=True)
    request = path.read_bytes()
    json.loads(request, object_pairs_hook=_unique_fields)
    plan = RegionalStudyPlan.model_validate_json(request)
    source = resolve_confined_path(project / 'project.json', [project], must_exist=True).read_bytes()
    origin = dict(project_dir=str(project), spec_sha256=hashlib.sha256(source).hexdigest(),
                  input_manifest_sha256=_inputs(project), request=str(path),
                  request_sha256=hashlib.sha256(request).hexdigest(), plan=plan.model_dump(mode='json'))
    plan_sha = canonical_digest(origin)
    manifest = json.loads((project / 'inputs/input_manifest.json').read_bytes(), object_pairs_hook=_unique_fields)
    if len({(p.group, p.role, p.field) for p in plan.parameters.values()}) != len(plan.parameters):
        raise ValueError('duplicate_regional_parameter')
    targets = {point.name: [(p.group, p.role, p.field, point.values[key]) for key, p in plan.parameters.items()]
               for point in plan.points}
    # Verify baseline compatibility before any directory is written.
    base_raw = json.loads(source, object_pairs_hook=_unique_fields)
    if base_raw.get('schema_version') != 3 or base_raw.get('source', {}).get('kind') == 'case_data':
        raise ValueError('regional_cold_source_required')
    original_udf = base_raw.get('udf')
    geometry = {item['rel_path']: item['sha256'] for item in manifest['entries'] if item['category'] == 'geometry'}
    prepared = []
    for point in plan.points:
        out = copy.deepcopy(base_raw)
        out.pop('udf', None)
        for section, role, field, value in targets[point.name]:
            if role not in out.get(section, {}):
                raise ValueError('unknown_regional_parameter:' + role + '.' + field)
            out[section][role][field] = dict(out[section][role][field], value=value) if field == 'gauge_pressure' else value
        # Provenance alone never selects a grid: require a registered path AND its bytes.
        mesh = point.mesh_derivation or {}
        if 'rel_path' in mesh:
            if (out['source']['kind'] != 'mesh' or not mesh.get('sha256')
                    or geometry.get(mesh['rel_path']) != mesh['sha256']):
                raise ValueError('regional_mesh_source_mismatch')
            out['source'].update(rel_path=mesh['rel_path'], sha256=mesh['sha256'])
            out['source'].pop('cell_count', None)
            if 'cell_count' in mesh:
                out['source']['cell_count'] = mesh['cell_count']
        out['project_slug'] = f'{plan.name}-{point.name}'
        spec, _ = normalize_project(out)
        metrics = spec['metrics'].keys() | spec.get('engineering', {}).get('derived', {}).keys()
        if not point.metric_targets.keys() <= metrics or plan.gci_metric is not None and plan.gci_metric not in metrics:
            raise ValueError('unfrozen_regional_metric')
        prepared.append((point, out))
    runs, stores, actions = [], [], set()
    for point, out in prepared:
        name = f'{plan.name}-{point.name}'
        folder = Path(init_project(project.parent, name, title=out.get('title'), physics_regime='steady-thermal')['project_dir'])
        for item in manifest['entries']:
            if original_udf and item['category'] == 'udf':
                continue
            original = resolve_confined_path(project / item['rel_path'], [project / 'inputs'], must_exist=True)
            entry = register_input_file(folder, original, category=item['category'], target_name=original.name)
            if entry['sha256'] != item['sha256']:
                raise ValueError('regional_input_drift')
        if original_udf:
            laws = {'energy_regions': original_udf['energy_regions'], 'drag_kg_m3_s': original_udf['drag_kg_m3_s']}
            udf, content = source_definition(normalize_project(out)[0], laws)
            out['udf'] = udf
            cfile = folder / 'work/omp_sources.c'
            cfile.write_bytes(content)
            register_input_file(folder, cfile, category='udf', target_name='omp_sources.c')
        serialized = json.dumps(out, indent=2, ensure_ascii=False, allow_nan=False)
        atomic_write_text(folder / 'project.json', serialized)
        run = init_project_run(folder, decision='Regional study v2 ' + plan_sha, run_id='point-' + point.name,
                               mesh_derivation=point.mesh_derivation,
                               task_parent=Path(runs[0]['run_dir']) if runs else None,
                               relationship='regional_point' if runs else 'regional_study')
        run_dir = Path(run['run_dir'])
        store = RunStore(run_dir)
        anchor = store.verify_spec_snapshot_integrity()
        if anchor.get('spec_sha256') != hashlib.sha256(serialized.encode()).hexdigest():
            raise ValueError('regional_member_changed')
        actions.update(compute_required_actions(anchor['spec']))
        stores.append(store)
        runs.append(dict(name=point.name, values=point.values, run_dir=str(run_dir), project_dir=str(folder),
                         run_id=run['run_meta']['run_id'], spec_sha256=anchor['spec_sha256'],
                         identity=member_identity(store, anchor, required=True)))
    definition = dict(origin=origin, runs=runs)
    digest = canonical_digest(definition)
    # The study root is published last. A partial set of branches cannot establish a plan.
    pin = dict(version=2, plan_sha256=plan_sha, definition_sha256=digest)
    for index in range(1, len(stores)):
        stores[index].bind_study(dict(pin, name=runs[index]['name']), regional=True)
    _check_control(origin)
    for store, row in zip(stores, runs, strict=True):
        if (row['identity'] != member_identity(store, required=True)
                or sha256_file(Path(row['project_dir']) / 'project.json') != row['spec_sha256']
                or _inputs(Path(row['project_dir'])) != row['identity']['input_manifest_sha256']
                or store is not stores[0] and store.get_kv('regional_study') != dict(pin, name=row['name'])):
            raise ValueError('regional_member_changed')
    stores[0].bind_study(dict(pin, name=runs[0]['name'], definition=definition), regional=True)
    return dict(name=plan.name, runs=runs, plan_sha256=plan_sha, definition_sha256=digest,
                requires_actions=sorted(actions), unstarted=True)


def _run_path(item):
    run = Path(item['run_dir'] if isinstance(item, dict) else item).absolute()
    return resolve_confined_path(run, [run.parent.parent], must_exist=True)


def _check_requested_member(item, row, publication):
    """An explicit assertion in a Run reference must agree with the same complete pin."""
    for expected in (row, row['identity']):
        if any(item[key] != value for key, value in expected.items() if key in item):
            raise ValueError('regional_requested_member_mismatch')
    for key in ('plan_sha256', 'definition_sha256'):
        if key in item and (not publication or item[key] != publication[key]):
            raise ValueError('regional_plan_changed')


def _published_members(first, selected, project_dir, *, capture):
    """Read bindings for execution or attach detached evidence for offline comparison."""
    lineage = first.task_identity()
    if not lineage or lineage['relationship'] not in ('regional_point', 'regional_study'):
        raise ValueError('regional_member_required')
    root = RunStore(lineage['root_dir'])
    publication = root.get_kv('regional_study')
    if not publication or publication.get('version') != 2 or 'definition' not in publication:
        raise ValueError('regional_plan_unpublished')
    definition = publication['definition']
    origin, runs = definition['origin'], definition['runs']
    control, plan = Path(origin['project_dir']), origin['plan']
    if project_dir is not None and Path(project_dir).resolve(strict=True) != control:
        raise ValueError('regional_control_mismatch')
    plan_sha = canonical_digest(origin)
    digest = canonical_digest(definition)
    if (publication['plan_sha256'] != plan_sha or publication['definition_sha256'] != digest
            or len(runs) != len(plan['points']) or len(runs) < 2 or Path(runs[0]['run_dir']) != root.run_dir):
        raise ValueError('regional_plan_changed')
    paths = [Path(row['run_dir']) for row in runs]
    if list(selected) != [path for path in paths if path in selected]:
        raise ValueError('regional_membership_or_order_mismatch')
    _check_control(origin)
    members = []
    root_id = runs[0]['identity']
    for index, (row, point) in enumerate(zip(runs, plan['points'], strict=True)):
        name, path, identity = point['name'], paths[index], row['identity']
        folder = control.parent / (plan['name'] + '-' + name)
        role = 'regional_point' if index else 'regional_study'
        if (path != folder / 'runs' / ('point-' + name) or Path(row['project_dir']) != folder
                or row['name'] != name or row['values'] != point['values'] or row['run_id'] != identity['run_id']
                or identity['relationship'] != role or identity['task_id'] != root_id['task_id']
                or identity['study_id'] != root_id['member_id'] or identity['point_id'] != identity['member_id']):
            raise ValueError('regional_membership_changed')
        item = selected.get(path)
        if isinstance(item, dict):
            _check_requested_member(item, row, publication)
        store = RunStore(path)
        evidence = read_assessment_facts(store, depth='full', include_history=True) if capture else store
        pin = dict(version=2, name=name, plan_sha256=plan_sha, definition_sha256=digest)
        if not index:
            pin['definition'] = definition
        anchor = evidence.verify_spec_snapshot_integrity()
        if (store.get_kv('regional_study') != pin or evidence.get_run_meta()['decision'] != 'Regional study v2 ' + plan_sha
                or anchor.get('spec_sha256') != row['spec_sha256']):
            raise ValueError('regional_plan_changed')
        if member_identity(store, anchor, required=True) != identity:
            raise ValueError('regional_member_changed')
        if capture:
            members.append((row, point, store, evidence, pin, path in selected))
    return publication, members


def regional_execution_pin(store):
    """A frozen branch must not execute before the root publishes the ordered family."""
    meta = store.get_kv('regional_study')
    lineage = store.get_kv('task_lineage') or {}
    if meta is None and lineage.get('relationship') not in ('regional_point', 'regional_study'):
        return None
    if meta and 'version' not in meta:
        raise ValueError('legacy_regional_study_read_only')
    publication, _ = _published_members(store, {store.run_dir: None}, None, capture=False)
    return publication['definition_sha256']


@contextmanager
def _regional_group(items, project_dir):
    """Load one published denominator via a selected Run, never by scanning sibling projects."""
    if not items:
        raise ValueError('regional_members_required')
    selected = {_run_path(item): item for item in items}
    if len(selected) != len(items):
        raise ValueError('duplicate_regional_member')
    first = RunStore(next(iter(selected)))
    meta = first.get_kv('regional_study')
    if not meta:
        raise ValueError('unregistered_regional_point')
    if 'version' not in meta:
        # A v1 point knows its own values but not its siblings, order or baseline bytes.
        rows = []
        for path in selected:
            store = RunStore(path)
            old = store.get_kv('regional_study')
            if (not old or 'version' in old or old.get('control') != meta.get('control')
                    or store.get_run_meta(flush_projections=False)['decision'] != 'Regional study ' + old['name']):
                raise ValueError('regional_legacy_mismatch')
            rows.append(dict(name=old['name'], values=old['values'], run_dir=str(path), selected=True,
                             assessment=member_assessment(store), comparison_eligible=False, state='unverified',
                             reason='legacy_membership_unverified'))
        yield None, rows
        return

    publication, members = _published_members(first, selected, project_dir, capture=True)
    yield publication, members
    _check_control(publication['definition']['origin'])
    for row, _, store, facts, pin, _ in members:
        if (store.get_kv('regional_study') != pin or member_identity(store, required=True) != row['identity']
                or store.get_run_meta(flush_projections=False)['decision'] != facts.meta['decision'] or facts.recheck(store)):
            raise ValueError('regional_member_changed')


def _pareto(rows):
    eligible = [row for row in rows if row['comparison_eligible']]
    objectives = {name for row in eligible for name in row['checks']}
    if not objectives or any(not objectives <= row['metrics'].keys() for row in eligible):
        return []

    def dominates(a, b):
        return (all(abs(a[k]) <= abs(b[k]) + 1e-15 for k in objectives)
                and any(abs(a[k]) < abs(b[k]) - 1e-15 for k in objectives))

    return [row['name'] for row in eligible
            if not any(dominates(other['metrics'], row['metrics']) for other in eligible if row is not other)]


def evaluate_study(runs, *, project_dir=None, gci_metric: str | None = None, gci_limit_pct: float | None = None):
    """Review only explicitly selected points; a subset never replaces the frozen denominator."""
    from ..post.study_validation import _grid_result, _regional_observations
    with _regional_group(runs, project_dir) as (publication, members):
        if publication is None:
            return dict(runs=members, planned=None, selected=len(members), all_qualified=False,
                        pareto_minimizing_abs=[], group_met=None, reason='legacy_membership_unverified')
        plan = publication['definition']['origin']['plan']
        metric, limit = plan['gci_metric'], plan['gci_limit_pct']
        if (gci_metric is not None and gci_metric != metric or gci_limit_pct is not None and gci_limit_pct != limit):
            raise ValueError('regional_gci_request_mismatch')
        rows, samples = [], []
        for member, point, store, facts, _, selected in members:
            row = dict(member, selected=selected, comparison_eligible=False, state='not_selected')
            if point['mesh_derivation'] is not None:
                row['mesh_derivation'] = point['mesh_derivation']
            rows.append(row)
            if not selected:
                continue
            review = member_assessment(store, facts=facts)
            row.update(assessment=review, verdict=Verdict.UNKNOWN.value, metrics={}, checks={},
                       state='blocked' if review['numerical']['state'] == 'blocked' else 'unqualified')
            targets = point['metric_targets']
            row['checks'] = {name: dict(ok=False, reason='missing_verified_metric') for name in targets}
            observations, reason = _regional_observations(facts, review, point)
            if reason:
                row['reason'] = reason
                if review['numerical']['state'] == 'rejected':
                    row['verdict'] = Verdict.FAIL.value
                elif row['state'] == 'blocked':
                    row['verdict'] = Verdict.BLOCKED.value
                if review['validity'] == 'stale':
                    row['state'] = 'stale'
                elif review['execution']['state'] == 'failed':
                    row['state'] = 'failed'
                continue
            values = {name: obs['value'] for name, obs in observations.items()}
            for name in targets or values:
                if name in values:
                    tol = None
                    if name in targets:
                        absolute, relative = targets[name]
                        tol = absolute + relative * abs(values[name])
                    row['checks'][name] = dict(observed=values[name], tolerance=tol, ok=True)
            first = next(iter(observations.values()))
            row.update(metrics=values, characteristic_h_m=first['h_m'],
                       source={k: first[k] for k in ('tx_id', 'receipt_sha256', 'cas_sha256', 'dat_sha256',
                                                     'source_sha256', 'tx_preview')})
            if not all(check['ok'] for check in row['checks'].values()):
                row['reason'] = 'missing_verified_metric'
                continue
            row.update(state='qualified', comparison_eligible=True, verdict=Verdict.EVIDENCE_COMPLETE.value)
            if metric in observations:
                samples.append(dict(observations[metric], name=row['name']))
        qualified = all(row['comparison_eligible'] for row in rows)
        result = dict(runs=rows, planned=len(rows), selected=len(runs), plan_sha256=publication['plan_sha256'],
                      definition_sha256=publication['definition_sha256'], pareto_minimizing_abs=_pareto(rows),
                      all_qualified=qualified)
        grids = []
        if metric:
            gci = dict(status='unavailable', metric=metric, meets_limit=None, qualified_count=len(samples))
            if any(row['values'] != rows[0]['values'] for row in rows):
                gci['reason'] = 'inconsistent_physical_parameters_for_gci'
            elif len(rows) != 3 or len(samples) != 3:
                gci['reason'] = 'requires_three_qualified_meshes'
            else:
                try:
                    gci = _grid_result(samples, gci_limit_pct=limit)
                except ValueError as exc:
                    gci['reason'] = str(exc)
                else:
                    gci.update(metric=metric, meshes=[obs['name'] for obs in gci['coarse_to_fine']], limit_pct=limit)
            result['gci'] = gci
            grids.append(dict(metrics={metric: gci}))
        result['assessment'] = study_assessment({row['name']: row for row in rows}, grids=grids)
        if metric and qualified and result['gci']['meets_limit'] is True:
            result['assessment']['research_goal_met'] = True
        result['group_met'] = result['assessment']['research_goal_met']
        return result
