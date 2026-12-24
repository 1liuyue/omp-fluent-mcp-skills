"""Cold-start v3 regional parameter study using independent project Run branches.

Supports boundary/mass-flow/temperature/pressure conditions, source power density
and thermal contact resistance. Never warm-starts across design points and never
writes into project.json after a point is materialized.
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .project import init_project, init_project_run, register_input_file
from .security import atomic_write_text
from .store import RunStore, sha256_file
from .tx.simulation_spec import _Strict, normalize_project
from .tx.spec_compiler import prepare_spec_snapshot
from .tx.udf import source_definition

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

    @model_validator(mode='after')
    def positive_metric_tolerance(self):
        if any(not isinstance(a, (int, float)) or not isinstance(r, (int, float)) or min(a, r) < 0 or not (a or r)
               or not math.isfinite(a) or not math.isfinite(r) for a, r in self.metric_targets.values()):
            raise ValueError('Invalid target tolerance')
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


def study_from_plan(project_dir, plan_path, *, register_deliver=False):
    project = Path(project_dir).resolve(strict=True)
    plan = RegionalStudyPlan.model_validate(json.loads(Path(plan_path).read_bytes()))
    targets = {point.name: [(p.group, p.role, p.field, point.values[key]) for key, p in plan.parameters.items()]
               for point in plan.points}
    # Verify baseline compatibility before any directory is written.
    base_raw = json.loads((project / 'project.json').read_bytes())
    original_udf = base_raw.get('udf')
    prepared = []
    for point in plan.points:
        out = copy.deepcopy(base_raw)
        out.pop('udf', None)
        for section, role, field, value in targets[point.name]:
            if section == 'boundaries':
                out[section][role][field] = dict(out[section][role][field], value=value) if field == 'gauge_pressure' else value
            else:
                out[section][role][field] = value
        out['project_slug'] = f'{plan.name}-{point.name}'
        normalize_project(out)
        prepared.append((point, out))
    runs = []
    for point, out in prepared:
        name = f'{plan.name}-{point.name}'
        folder = Path(init_project(project.parent, name, title=out.get('title'), physics_regime='steady-thermal')['project_dir'])
        manifest = json.loads((project / 'inputs/input_manifest.json').read_bytes())
        for item in manifest['entries']:
            if original_udf and item['category'] == 'udf':
                continue
            register_input_file(folder, project / item['rel_path'], category=item['category'],
                                target_name=Path(item['rel_path']).name)
        if original_udf:
            laws = {'energy_regions': original_udf['energy_regions'], 'drag_kg_m3_s': original_udf['drag_kg_m3_s']}
            udf, content = source_definition(normalize_project(out)[0], laws)
            out['udf'] = udf
            cfile = folder / 'work/omp_sources.c'
            cfile.write_bytes(content)
            register_input_file(folder, cfile, category='udf', target_name='omp_sources.c')
        atomic_write_text(folder / 'project.json', json.dumps(out, indent=2, ensure_ascii=False, allow_nan=False))
        run = init_project_run(folder, decision='Regional study ' + point.name, run_id='point-' + point.name)
        run_dir = Path(run['run_dir'])
        store = RunStore(run_dir)
        store.set_kv('regional_study', dict(control=project.name, name=point.name, values=point.values,
                                           metric_targets={k: list(v) for k, v in point.metric_targets.items()}))
        runs.append(dict(name=point.name, values=point.values, run_dir=str(run_dir), project_dir=str(folder),
                         run_id=run['run_meta']['run_id'], spec_sha256=store.verify_spec_snapshot_integrity()['spec_sha256']))
    return dict(name=plan.name, runs=runs, requires_actions=sorted({'solve', 'qualify'} | ({'udf'} if 'udf' in base_raw else set())),
                unstarted=True)


def evaluate_study(runs):
    """Compare verified Run receipts against their frozen study metadata (never caller metrics)."""
    from .post.regional_reference import benchmark_inputs
    from .post.solve_evidence import evidence_check
    rows = []
    for item in runs:
        run = Path(item['run_dir'] if isinstance(item, dict) else item)
        store, spec, _ = benchmark_inputs(run)
        study = store.get_kv('regional_study')
        if not study:
            raise ValueError('Run is not a registered regional_study point')
        evidence = evidence_check(store, spec)
        values = evidence.get('regional', {}).get('observables', {})
        checks = {}
        for name, (a, r) in study['metric_targets'].items():
            if name not in values:
                checks[name] = dict(ok=False, reason='missing_verified_metric')
            else:
                observed = values[name]
                tol = a + r * abs(observed)
                checks[name] = dict(observed=observed, tolerance=tol, ok=evidence['verdict'] == 'EVIDENCE-COMPLETE')
        if not checks:
            checks = {name: dict(observed=value, tolerance=None, ok=evidence['verdict'] == 'EVIDENCE-COMPLETE')
                      for name, value in values.items()}
        rows.append(dict(name=study['name'], values=study['values'], run_dir=str(run), verdict=evidence['verdict'],
                         metrics=values, checks=checks, state='qualified' if evidence['verdict'] == 'EVIDENCE-COMPLETE' else 'unqualified'))
    objectives = {name for r in rows for name, c in r['checks'].items() if c.get('ok')}
    frontier = []
    for candidate in rows:
        if candidate['state'] != 'qualified':
            continue
        dominated = False
        for other in rows:
            if other is candidate or other['state'] != 'qualified':
                continue
            # Minimize objective magnitudes when targets are declared positive; caller orders trade-offs explicitly.
            if all(abs(other['metrics'][k]) <= abs(candidate['metrics'][k]) + 1e-15 for k in objectives if k in other['metrics']) and any(
                    abs(other['metrics'][k]) < abs(candidate['metrics'][k]) - 1e-15 for k in objectives if k in candidate['metrics']):
                dominated = True
                break
        if not dominated:
            frontier.append(candidate['name'])
    return dict(runs=rows, pareto_minimizing_abs=frontier, all_qualified=all(r['state'] == 'qualified' for r in rows))
