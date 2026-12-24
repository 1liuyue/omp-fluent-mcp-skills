"""Generate a new, SI, unit-depth v3 project. The caller supplies physics, never mesh IDs."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ..jobs.batch_runner import BatchSubprocessRunner
from ..jobs.supervision import check_budget
from ..project import check_project, init_project, register_input_file, validate_project_slug
from ..security import atomic_write_text
from ..store import sha256_file
from ..tx.regional_setup import setup_issues
from ..tx.simulation_spec import Quantity, _Strict, normalize_project
from ..tx.spec_compiler import _unique_fields
from ..tx.udf import SourceLaws, source_definition


class Bounds(_Strict):
    box_m: list[float] = Field(min_length=4, max_length=4)

    @model_validator(mode='after')
    def ordered(self):
        a, b, c, d = self.box_m
        if a > c or b > d or (a == c and b == d):
            raise ValueError('Expected nonempty [xmin,ymin,xmax,ymax] in metres')
        return self


class Rectangle(Bounds):
    @model_validator(mode='after')
    def positive(self):
        a, b, c, d = self.box_m
        if a == c or b == d:
            raise ValueError('Expected positive rectangle dimensions')
        return self


class Disk(_Strict):
    center_m: list[float] = Field(min_length=2, max_length=2)
    radius_m: float = Field(gt=0)


class RegionShape(_Strict):
    add: list[Rectangle | Disk] = Field(min_length=1)
    subtract: list[Rectangle | Disk] = Field(default_factory=list)
    expected_area_m2: float | None = Field(default=None, gt=0)


class Refinement(Rectangle):
    size_m: float = Field(gt=0)


class PlanarRecipe(_Strict):
    topology: Literal['quad', 'tri']
    regions: dict[str, RegionShape] = Field(min_length=1)
    selectors: dict[str, Annotated[list[Bounds], Field(min_length=1)]] = Field(default_factory=dict)
    remaining_walls: dict[str, str] = Field(default_factory=dict)
    interface_selectors: dict[str, Annotated[list[Bounds], Field(min_length=1)]] = Field(default_factory=dict)
    refinements: list[Refinement] = Field(default_factory=list)
    max_size_m: float = Field(gt=0)
    max_cells: int = Field(gt=0)
    tolerance: float = Field(gt=0, le=.05)
    min_sicn: float = Field(gt=0, le=1)
    sources: SourceLaws | None = None
    planar_depth: Quantity | None = None


def _parameters(cfg, spec):
    if (cfg.regions.keys() != spec['regions'].keys() or spec['regime']['turbulent'] or not spec['physics']['energy']):
        raise ValueError('Require matching regions and laminar thermal or conduction physics')
    if issues := setup_issues(spec):
        raise ValueError(issues)
    if any(r.size_m >= cfg.max_size_m for r in cfg.refinements):
        raise ValueError('Refinements must be finer than the bulk size')
    if cfg.topology == 'quad' and any(isinstance(s, Disk) for r in cfg.regions.values() for s in r.add+r.subtract):
        raise ValueError('Cartesian quadrilaterals require rectangular primitives; use tri for disks')
    faces = {k: dict(row, **spec['bindings'][k]) for k, row in spec['boundaries'].items()}
    pairs = {k: dict(row, **spec['interface_bindings'][k]) for k, row in spec['interfaces'].items()}
    if (cfg.interface_selectors.keys() - pairs.keys() or any(p['kind'] != 'thermal-contact' or
            p['connection'] != 'nonconformal' for p in pairs.values())):
        raise ValueError('Expected declared nonconformal thermal wall pairs')
    for region, role in cfg.remaining_walls.items():
        face = faces.get(role)
        if not face or face['region'] != region or face['kind'] != 'wall' or role in cfg.selectors:
            raise ValueError('Invalid remaining wall: ' + role)
    if set(cfg.remaining_walls.values()) | cfg.selectors.keys() != faces.keys() or any(
            f['zone_id'] is not None for f in faces.values()):
        raise ValueError('Bind every boundary by role without numeric IDs')
    names = list(spec['region_bindings'].values()) + [f['zone'] for f in faces.values()]
    names += [p[side] for p in pairs.values() for side in ('zone', 'shadow_zone')]
    if any(not re.fullmatch('[a-z][a-z0-9_-]{0,62}', n) or re.fullmatch('interior-[0-9]+', n) for n in names):
        raise ValueError('Expected lowercase Fluent zone names; interior-N is reserved')
    return dict(recipe=cfg.model_dump(exclude_none=True, exclude={'sources'}), faces=faces, pairs=pairs,
                regions={k: dict(zone=spec['region_bindings'][k], kind=r['kind']) for k, r in spec['regions'].items()})


def prepare_planar(recipe, intent, prompt, output):
    """Publish atomically only after binding, mesh accounting and full project preflight."""
    if importlib.util.find_spec('gmsh') is None:
        return dict(status='unavailable', reason='gmsh_not_installed')
    from . import gmsh_planar
    target = Path(output).resolve()
    slug = validate_project_slug(target.name)
    if target.exists() or 'inputs' in {s.lower() for s in target.parts}:
        raise ValueError('Expected a new project outside immutable inputs')
    files = [Path(p).resolve(strict=True) for p in (recipe, intent, prompt)]
    hashes = [sha256_file(p) for p in files]
    cfg = PlanarRecipe.model_validate(json.loads(files[0].read_bytes(), object_pairs_hook=_unique_fields))
    raw = json.loads(files[1].read_bytes(), object_pairs_hook=_unique_fields)
    if not isinstance(raw, dict) or raw.get('schema_version') != 3 or {'source','udf'} & raw.keys():
        raise ValueError('Supply v3 intent without source or udf')
    raw.update(project_slug=slug, source=dict(kind='mesh', dimension=2, coord_unit='m',
               planar_depth=cfg.planar_depth.model_dump() if cfg.planar_depth else dict(
                   value=1., unit='m', confirmed=True, origin='unit-depth planar recipe'),
               rel_path='inputs/geometry/planar.msh', sha256='0'*64))
    raw.setdefault('mesh_profile', 'cht-solid-fluid')
    spec, _ = normalize_project(raw)
    params = _parameters(cfg, spec)
    limits = spec['resource_limits']
    target.parent.mkdir(parents=True, exist_ok=True)
    check_budget(target.parent, limits, 0, admission=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='.planar-') as tmp:
        work = Path(tmp)
        job = BatchSubprocessRunner(allowed_executables=[sys.executable]).run_batch(
            executable=sys.executable, script_path=gmsh_planar.__file__, work_dir=work, payload=params,
            timeout_s=limits['max_wall_seconds'])
        if job.status != 'completed' or not job.result:
            raise ValueError(f'planar_{job.status}:{job.stderr_tail.splitlines()[-1:]}')
        check_budget(work, limits, job.elapsed_s)
        project = Path(init_project(work/'output', slug, title=raw.get('title'), physics_regime='steady-thermal')['project_dir'])
        entry = register_input_file(project, work/'planar.msh')
        raw['source'].update(sha256=entry['sha256'], cell_count=job.result['cell_count'])
        for path, digest, name in zip(files, hashes, ('planar-recipe.json', 'planar-intent.json', None), strict=True):
            reg = register_input_file(project, path, category='reference' if name else 'prompts', target_name=name)
            if reg['sha256'] != digest:
                raise ValueError('Planar input changed during generation')
        if cfg.sources:
            raw['udf'], content = source_definition(spec, cfg.sources.model_dump())
            source = work/'omp_sources.c'
            source.write_bytes(content)
            register_input_file(project, source, category='udf')
        receipt = dict(job.result, recipe_sha256=hashes[0], mesh_sha256=entry['sha256'], native_quality='pending')
        evidence = work/'planar-mesh.json'
        atomic_write_text(evidence, json.dumps(receipt, indent=2, allow_nan=False))
        register_input_file(project, evidence, category='reference')
        atomic_write_text(project/'project.json', json.dumps(raw, indent=2, allow_nan=False))
        freeze = check_project(project)
        project.rename(target)
    return dict(status='ok', project_dir=str(target), mesh=raw['source'], freeze=freeze, **receipt)
