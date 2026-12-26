"""Cold-start v3 regional parameter study using independent project Run branches.

Supports boundary/mass-flow/temperature/pressure conditions, source power density
thermal contact resistance and MRF angular speed. Never warm-starts across design points and never
writes into project.json after a point is materialized.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from ..project import init_project, init_project_run, register_input_file
from ..security import atomic_write_text
from ..store import RunStore, sha256_file
from ..tx.simulation_spec import _Strict, normalize_project
from .performance_curve import PerformanceCurve, curve_binding, curve_point, summarize_curve
from ..tx.udf import source_definition

FIELDS = {'velocity_m_s', 'mass_flow_kg_s', 'temperature_k', 'heat_flux_w_m2', 'gauge_pressure',
          'power_density_w_m3', 'contact_resistance_m2_k_w'}


class RegionalParameter(_Strict):
    group: Literal['boundaries', 'sources', 'interfaces', 'mrf']
    role: str
    field: str
    minimum: float
    maximum: float

    @model_validator(mode='after')
    def bounds(self):
        allowed = {'omega_rad_s'} if self.group == 'mrf' else FIELDS
        if self.field not in allowed or not math.isfinite(self.minimum) or not math.isfinite(self.maximum) or self.minimum > self.maximum:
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
    performance_curve: PerformanceCurve | None = None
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
    baseline = (project / 'project.json').read_bytes()
    base_raw = json.loads(baseline)
    normalized = []
    original_udf = base_raw.get('udf')
    prepared = []
    for point in plan.points:
        out = copy.deepcopy(base_raw)
        out.pop('udf', None)
        for section, role, field, value in targets[point.name]:
            if section == 'mrf':
                if not out['regions'].get(role, {}).get('mrf'):
                    raise ValueError('missing MRF region: ' + role)
                out['regions'][role]['mrf'][field] = value
            elif section == 'boundaries':
                if field == 'gauge_pressure':
                    original = out[section][role][field]
                    # Curve design tables always use Pa regardless of the baseline quantity unit.
                    unit = 'Pa' if plan.performance_curve else original['unit']
                    value = dict(original, unit=unit, value=value)
                out[section][role][field] = value
            else:
                out[section][role][field] = value
        out['project_slug'] = f'{plan.name}-{point.name}'
        effective, _ = normalize_project(out)
        if plan.performance_curve:
            normalized.append((point, effective))
        prepared.append((point, out))
    binding = curve_binding(plan, hashlib.sha256(baseline).hexdigest(), normalized) if plan.performance_curve else None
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
        run = init_project_run(folder, decision='Regional study ' + point.name, run_id='point-' + point.name,
                               mesh_derivation=point.mesh_derivation)
        run_dir = Path(run['run_dir'])
        store = RunStore(run_dir)
        study_meta = dict(
            control=project.name,
            name=point.name,
            values=point.values,
            metric_targets={k: list(v) for k, v in point.metric_targets.items()},
        )
        if plan.gci_metric is not None:
            study_meta['gci_metric'] = plan.gci_metric
            study_meta['gci_limit_pct'] = plan.gci_limit_pct
        if point.mesh_derivation is not None:
            study_meta['mesh_derivation'] = point.mesh_derivation
        if binding:
            study_meta['performance_curve'] = binding
        store.set_kv('regional_study', study_meta)
        runs.append(dict(name=point.name, values=point.values, run_dir=str(run_dir), project_dir=str(folder),
                         run_id=run['run_meta']['run_id'], spec_sha256=store.verify_spec_snapshot_integrity()['spec_sha256']))
    return dict(name=plan.name, runs=runs, **({'performance_curve': binding} if binding else {}), requires_actions=sorted({'solve', 'qualify'} | ({'udf'} if 'udf' in base_raw else set())),
                unstarted=True)


def _effective_mesh_size(study: dict[str, Any], spec: dict[str, Any]) -> float | None:
    deriv = study.get('mesh_derivation') or {}
    h = deriv.get('characteristic_h_m')
    if isinstance(h, (int, float)) and not isinstance(h, bool) and math.isfinite(float(h)) and float(h) > 0:
        return float(h)
    cells = deriv.get('cell_count') or spec.get('source', {}).get('cell_count')
    dim = spec.get('source', {}).get('dimension')
    if (isinstance(cells, int) and not isinstance(cells, bool) and cells > 0
            and isinstance(dim, int) and dim in (2, 3)):
        return float(cells) ** (-1.0 / float(dim))
    return None


def evaluate_study(runs, *, gci_metric: str | None = None, gci_limit_pct: float | None = None):
    """Compare verified Run receipts against their frozen study metadata (never caller metrics)."""
    from ..physics.scales import compute_gci
    from ..post.solve_evidence import evidence_check
    rows = []
    mesh_samples: list[tuple[float, float, str, dict[str, Any]]] = []
    detected_gci_metric = gci_metric
    detected_gci_limit = gci_limit_pct
    binding = None
    for item in runs:
        run = Path(item['run_dir'] if isinstance(item, dict) else item)
        store = RunStore(run)
        integrity = store.verify_spec_snapshot_integrity()
        if not integrity.get('ok'):
            raise ValueError(f"Frozen spec snapshot integrity check failed for {run}: {integrity.get('reason')}")
        if not integrity.get('anchored') or not integrity.get('spec'):
            raise ValueError('unanchored study specification')
        spec = integrity['spec']
        study = store.get_kv('regional_study')
        if not study:
            raise ValueError('Run is not a registered regional_study point')
        if not rows:
            binding = study.get('performance_curve')
        elif binding != study.get('performance_curve'):
            raise ValueError('cannot mix different performance_curve studies or baselines')
        if detected_gci_metric is None and study.get('gci_metric'):
            detected_gci_metric = str(study['gci_metric'])
        if detected_gci_limit is None and study.get('gci_limit_pct') is not None:
            detected_gci_limit = float(study['gci_limit_pct'])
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
        h_eff = _effective_mesh_size(study, spec)
        row = dict(
            name=study['name'],
            values=study['values'],
            run_dir=str(run),
            verdict=evidence['verdict'],
            metrics=values,
            checks=checks,
            state='qualified' if evidence['verdict'] == 'EVIDENCE-COMPLETE' else 'unqualified',
        )
        if binding:
            point, reason = curve_point(binding, study, spec, evidence)
            if point is None:
                row.update(state='unqualified', curve_reason=reason)
            else:
                row['curve_point'] = point
        if h_eff is not None:
            row['characteristic_h_m'] = h_eff
        if study.get('mesh_derivation') is not None:
            row['mesh_derivation'] = study['mesh_derivation']
        rows.append(row)
        if detected_gci_metric and row['state'] == 'qualified' and h_eff is not None and detected_gci_metric in values:
            raw_metric = values[detected_gci_metric]
            if isinstance(raw_metric, (int, float)) and not isinstance(raw_metric, bool) and math.isfinite(float(raw_metric)):
                mesh_samples.append((h_eff, float(raw_metric), study['name'], dict(study['values'])))
    if binding:
        curve = summarize_curve(binding, rows)
        return dict(runs=rows, performance_curve=curve, all_qualified=curve['complete'])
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
    out: dict[str, Any] = dict(
        runs=rows,
        pareto_minimizing_abs=frontier,
        all_qualified=all(r['state'] == 'qualified' for r in rows),
    )
    if detected_gci_metric:
        limit = float(detected_gci_limit if detected_gci_limit is not None else 5.0)
        if len(mesh_samples) == 3:
            ordered = sorted(mesh_samples, key=lambda pair: pair[0], reverse=True)
            (h3, phi_c, n_c, v_c), (h2, phi_m, n_m, v_m), (h1, phi_f, n_f, v_f) = ordered
            same_physics = (
                json.dumps(v_c, sort_keys=True) == json.dumps(v_m, sort_keys=True) == json.dumps(v_f, sort_keys=True)
            )
            if not same_physics:
                out['gci'] = dict(
                    status='unavailable',
                    reason='inconsistent_physical_parameters_for_gci',
                    metric=detected_gci_metric,
                    meshes=[n_c, n_m, n_f],
                )
            elif h3 > h2 > h1 > 0:
                grid = compute_gci(phi_c, phi_m, phi_f, h2 / h1, h3 / h2)
                grid['metric'] = detected_gci_metric
                grid['meshes'] = [n_c, n_m, n_f]
                grid['limit_pct'] = limit
                if grid.get('gci_fine_pct') is not None:
                    grid['meets_limit'] = grid['gci_fine_pct'] <= limit
                out['gci'] = grid
            else:
                out['gci'] = dict(status='unavailable', reason='non_monotonic_mesh_sizes', metric=detected_gci_metric)
        else:
            out['gci'] = dict(
                status='unavailable',
                reason='requires_three_qualified_meshes',
                metric=detected_gci_metric,
                qualified_count=len(mesh_samples),
            )
    return out
