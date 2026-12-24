"""Prepare an external, SI regional mesh before freezing a v3 solver Run."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Annotated

from pydantic import Field, model_validator

from ..geometry.step_audit import audit_step_file
from ..jobs.batch_runner import BatchSubprocessRunner
from ..jobs.supervision import check_budget
from ..project import check_project, init_project, register_input_file, validate_project_slug, verify_inputs_integrity
from ..security import atomic_write_text, resolve_confined_path, stage_verified_input
from ..store import sha256_file
from ..tx.regional_setup import setup_issues
from ..tx.simulation_spec import Source, _Strict, normalize_project
from ..tx.spec_compiler import _unique_fields
from ..verdicts import MECHANICAL_MAX_VERDICT
from .h5_audit import MESH_PROFILES


_PROFILE = 'cht-solid-fluid'


class VolumeSelector(_Strict):
    centroid_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    volume_m3: float | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def constrained(self):
        if self.centroid_m is None and self.volume_m3 is None:
            raise ValueError('Each volume needs a centroid or volume constraint')
        return self


Selectors = dict[str, Annotated[list[dict], Field(min_length=1)]]


class RegionalMeshRecipe(_Strict):
    volumes: dict[str, VolumeSelector] = Field(min_length=2)
    selectors: Selectors = Field(default_factory=dict)
    remaining_walls: dict[str, str] = Field(default_factory=dict)
    interface_selectors: Selectors = Field(default_factory=dict)
    max_size_m: float = Field(gt=0)
    max_cells: int = Field(gt=0)
    min_sicn: float = Field(gt=0, le=1)
    optimize_netgen: bool = False
    tolerance: float = Field(gt=0, le=.05)


def _parameters(raw, recipe):
    spec, _ = normalize_project(raw)
    src = spec['source']
    if (spec.get('schema_version') != 3 or src['kind'] != 'step' or src['dimension'] != 3
            or src.get('cell_count') is not None or spec.get('mesh_profile')):
        raise ValueError('Require v3 unmeshed 3D STEP intent')
    issues = [row for row in setup_issues(spec) if row['code'] != 'regional_mesh_required']
    if issues:
        raise ValueError(issues)
    if not spec['physics']['energy']:
        raise ValueError('Thermal contact requires energy')
    if spec['regime']['turbulent']:
        raise ValueError('Turbulent regions require a verified boundary-layer recipe')
    if recipe.volumes.keys() != spec['regions'].keys():
        raise ValueError('Expected one selector per region')
    regions = {r: dict(row, zone=spec['region_bindings'][r]) for r, row in spec['regions'].items()}
    contacts = {r: dict(row, **spec['interface_bindings'][r]) for r, row in spec['interfaces'].items()}
    boundaries = {r: dict(row, **spec['bindings'][r]) for r, row in spec['boundaries'].items()}
    if not contacts or any(c['kind'] != 'thermal-contact' or c['connection'] != 'nonconformal' for c in contacts.values()):
        raise ValueError('Require nonconformal thermal contacts with explicit wall pairs')
    if recipe.interface_selectors.keys() - contacts.keys():
        raise ValueError('Unknown interface selector')
    if any(bc['zone_id'] is not None for bc in boundaries.values()):
        raise ValueError('Do not prescribe solver IDs for generated boundaries')
    for region, role in recipe.remaining_walls.items():
        bc = boundaries.get(role)
        if not bc or bc['region'] != region or bc['kind'] != 'wall' or role in recipe.selectors:
            raise ValueError('Invalid remaining wall: ' + role)
    if recipe.selectors.keys() | set(recipe.remaining_walls.values()) != boundaries.keys():
        raise ValueError('Incomplete boundary selectors')
    names = [v['zone'] for rows in (regions, boundaries, contacts) for v in rows.values()]
    names.extend(c['shadow_zone'] for c in contacts.values())
    if any(not re.fullmatch(r'[a-z][a-z0-9_-]{0,62}', n) or re.fullmatch(r'interior-\d+', n) for n in names):
        raise ValueError('Require lowercase Fluent zone names; interior-N is reserved')
    return dict(regions=regions, contacts=contacts, boundaries=boundaries, recipe=recipe.model_dump(exclude_none=True),
                min_equivolume_ratio=MESH_PROFILES[_PROFILE].min_orthogonal_quality)


def _publish(parent, slug, raw, params, result, work, staged, audit):
    mesh = work/'regional.msh'
    payload = dict(raw, project_slug=slug, mesh_profile=_PROFILE, source=dict(
        kind='mesh', coord_unit='m', dimension=3, cell_count=result['cell_count'],
        rel_path='inputs/geometry/regional.msh', sha256=sha256_file(mesh)))
    spec, physical = normalize_project(payload)
    if setup_issues(spec) or normalize_project(raw)[1] != physical:
        raise ValueError('Regional mesh handoff changed frozen physics')
    receipt = dict(producer='gmsh', input_sha256=audit['sha256'], mesh_sha256=payload['source']['sha256'],
                   step_unit=audit['length_unit'], recipe=params['recipe'], native_quality='pending', **result)
    receipt_file = work/'regional-mesh.json'
    atomic_write_text(receipt_file, json.dumps(receipt, indent=2, allow_nan=False))
    intent = work/'regional-intent.json'
    atomic_write_text(intent, json.dumps(raw, indent=2, allow_nan=False))
    # Only a complete, verified sibling project becomes visible at the requested path.
    project = Path(init_project(work/'output', slug, title=raw.get('title'), physics_regime='steady-thermal')['project_dir'])
    if register_input_file(project, staged)['sha256'] != audit['sha256']:
        raise ValueError('STEP changed during preparation')
    if register_input_file(project, mesh)['sha256'] != payload['source']['sha256']:
        raise ValueError('Mesh changed during preparation')
    for path in (receipt_file, intent):
        register_input_file(project, path, category='reference')
    prompts = parent/'inputs/prompts'
    manifest = json.loads((parent/'inputs/input_manifest.json').read_bytes())
    for item in manifest['entries']:
        if item['category'] == 'prompts':
            path = resolve_confined_path(parent/item['rel_path'], [prompts], must_exist=True)
            if register_input_file(project, path, category='prompts')['sha256'] != item['sha256']:
                raise ValueError('Prompt changed during preparation')
    atomic_write_text(project/'project.json', json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False))
    check = check_project(project)
    target = parent.parent/slug
    if target.exists():
        raise ValueError('Project already exists: ' + slug)
    project.rename(target)
    return dict(status='ok', project_dir=str(target), mesh=payload['source'], regions=result['regions'],
                receipt='inputs/reference/regional-mesh.json', native_quality='pending', freeze=check)


def prepare_regional_mesh(project_dir, *, recipe_path=None, child=None, inspect=False):
    """Inspect or derive a new project; never change the registered STEP project."""
    project = Path(project_dir).resolve(strict=True)
    if inspect:
        if recipe_path or child:
            raise ValueError('Inspection does not create a child or accept a recipe')
    else:
        if not recipe_path or not child:
            raise ValueError('Specify --recipe and --child, or --inspect')
        child = validate_project_slug(child)
        if (project.parent/child).exists():
            raise ValueError('Project already exists: ' + child)
    if importlib.util.find_spec('gmsh') is None:
        return dict(status='unavailable', reason='gmsh_not_installed')
    from . import gmsh_regional
    manifest_path = resolve_confined_path(project/'inputs/input_manifest.json', [project], must_exist=True)
    original_manifest = sha256_file(manifest_path)
    if verify_inputs_integrity(project)['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('Registered input changed')
    intent = resolve_confined_path(project/'project.json', [project], must_exist=True)
    original_spec = sha256_file(intent)
    raw = json.loads(intent.read_bytes(), object_pairs_hook=_unique_fields)
    if not isinstance(raw, dict) or raw.get('schema_version') != 3:
        raise ValueError('Expected a v3 project')
    source = Source.model_validate(raw['source'])
    if source.kind != 'step' or source.dimension != 3:
        raise ValueError('Expected a 3D STEP source')
    step = resolve_confined_path(project/source.rel_path, [project/'inputs/geometry'], must_exist=True)
    manifest = json.loads(manifest_path.read_bytes())
    entries = [e for e in manifest['entries'] if e['rel_path'] == source.rel_path]
    if len(entries) != 1 or entries[0]['sha256'] != source.sha256:
        raise ValueError('Unregistered STEP or source hash mismatch')
    audit = audit_step_file(step)
    if (audit['verdict'] != MECHANICAL_MAX_VERDICT.value or audit['length_unit'] != source.coord_unit
            or audit['pitfalls'] or audit['sha256'] != source.sha256):
        raise ValueError(f"STEP audit failed: {audit['reason']}:{audit['length_unit']}:{audit['pitfalls']}")
    params = {}
    if not inspect:
        recipe = RegionalMeshRecipe.model_validate(json.loads(Path(recipe_path).read_bytes(), object_pairs_hook=_unique_fields))
        params = _parameters(raw, recipe)
        check_budget(project, raw['resources'], 0, admission=True)
    with tempfile.TemporaryDirectory(dir=project.parent, prefix='.regional-') as tmp:
        work = Path(tmp)
        staged, _ = stage_verified_input(src_path=step, allowed_src_roots=[project/'inputs/geometry'],
                                          staging_dir=work/'geometry', expected_sha256=source.sha256)
        batch = BatchSubprocessRunner(allowed_executables=[sys.executable]).run_batch(
            executable=sys.executable, script_path=gmsh_regional.__file__, work_dir=work,
            payload=dict(params, source_path=str(staged)), timeout_s=120 if inspect else raw['resources']['max_wall_seconds'])
        if batch.status != 'completed' or not batch.result:
            raise ValueError(f'gmsh_{batch.status}:{batch.stderr_tail.splitlines()[-1:]}')
        if sha256_file(step) != source.sha256 or sha256_file(staged) != source.sha256:
            raise ValueError('STEP changed during preparation')
        if inspect:
            return dict(status='ok', coord_unit='m', step_unit=source.coord_unit, sha256=source.sha256, **batch.result)
        check_budget(project, raw['resources'], batch.elapsed_s)
        if sha256_file(manifest_path) != original_manifest or sha256_file(intent) != original_spec:
            raise ValueError('Source project changed during generation')
        return _publish(project, child, raw, params, batch.result, work, staged, audit)
