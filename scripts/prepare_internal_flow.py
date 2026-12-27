"""Prepare an SI round duct, rectangular bend or connected STEP pipe network. Never launches a solver."""

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Literal

from pydantic import Field, PositiveFloat

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))

from omp_platform.geometry.bend import BendFrame
from omp_platform.meshing.rectangular_bend import sweep_bend
from omp_platform.geometry.pipe_ports import PortRequest
from omp_platform.meshing.internal_flow import register_flow
from omp_platform.meshing.junction import mesh_junction
from omp_platform.meshing.round_duct import sweep_pipe
from omp_platform.post.internal_flow import observe_internal_flow
from omp_platform.project import validate_project_slug
from omp_platform.store import sha256_file
from omp_platform.tx.spec_compiler import _unique_fields
from omp_platform.tx.spec_fields import Resources, RelaxationFactor, RelaxationField, _Strict


class Duct(_Strict):
    kind: Literal['duct']
    diameter_m: PositiveFloat
    length_m: PositiveFloat
    rings: int = Field(ge=4, le=100)
    sectors: int = Field(ge=12)
    step_m: PositiveFloat
    taps_m: list[PositiveFloat] = Field(min_length=3)
    speed_m_s: PositiveFloat
    gauge_pressure_pa: float


class Bend(_Strict):
    kind: Literal['bend']
    frame: BendFrame
    radial_cells: int = Field(ge=4, le=1024)
    span_cells: int = Field(ge=4, le=1024)
    upstream_cells: int = Field(ge=1)
    arc_cells: int = Field(ge=1)
    downstream_cells: int = Field(ge=1)
    speed_m_s: PositiveFloat
    gauge_pressure_pa: float


class Network(_Strict):
    kind: Literal['network']
    ports: PortRequest
    outlet_count: int = Field(ge=1)
    tolerance_m: PositiveFloat
    layers: int = Field(ge=1, le=100)
    growth: float = Field(gt=1, le=2)
    size_ratio: float = Field(gt=.01, le=.5)
    rim_segments: int | None = Field(default=None, ge=24, le=4096)


class Controls(_Strict):
    passage: Duct | Network | Bend = Field(discriminator='kind')
    density_kg_m3: PositiveFloat
    viscosity_pa_s: PositiveFloat
    intensity: float = Field(gt=0, le=1)
    viscosity_ratio: PositiveFloat
    coupling: Literal['Coupled','SIMPLE'] = 'Coupled'
    relaxation: dict[RelaxationField, RelaxationFactor] | None = None
    courant_number: PositiveFloat | None = None
    residual_limit: float = Field(gt=0, le=.001)
    iterations: int = Field(ge=80)
    first_height_m: PositiveFloat
    target_p95: float = Field(gt=0, le=1)
    max_refinements: int = Field(ge=0)
    max_cells: int = Field(gt=0)
    resources: Resources


def _derive(parent, cfg, files):
    """Verify the parent solve, constrained inputs and remaining budget before remeshing."""
    root = parent.parent.parent/'inputs'
    for src, category, digest in files:
        if sha256_file(root/category/src.name) != digest:
            raise ValueError('parent_inputs_changed')
    obs = observe_internal_flow(parent, target_p95=cfg.target_p95, max_cells=cfg.max_cells)
    record = json.loads((root/'reference/discretization.json').read_bytes(), object_pairs_hook=_unique_fields)
    remaining = record['recipe']['remaining_attempts']
    if not 0 < remaining <= cfg.max_refinements:
        raise ValueError('no_remaining_refinements')
    wall = obs['feedback']['walls']['wall']
    if wall['status'] != 'refine' or obs['feedback']['cell_count'] >= cfg.max_cells:
        raise ValueError('refinement_not_indicated_or_budget_exhausted')
    lineage = {k:obs[k] for k in ('run_id','snapshot_sha256','cas_sha256','dat_sha256','receipt_sha256')}
    return wall['proposed_height_m'], remaining-1, lineage


def prepare(config, output, *, step=None, parent=None, prompt=None):
    output = output.resolve()
    validate_project_slug(output.name)
    files = [(config, 'prompts', sha256_file(config))]
    if prompt is not None:
        files.append((prompt, 'prompts', sha256_file(prompt)))
    cfg = Controls.model_validate(json.loads(config.read_bytes(), object_pairs_hook=_unique_fields))
    passage = cfg.passage
    if isinstance(passage, Network) != (step is not None):
        raise ValueError('only_network_requires_step')
    if step:
        files.append((step, 'geometry', sha256_file(step)))
    height, remaining, lineage = cfg.first_height_m, cfg.max_refinements, None
    if parent:
        height, remaining, lineage = _derive(parent.resolve(strict=True), cfg, files)
    recipe = cfg.model_dump(exclude={'passage','resources','first_height_m','max_refinements'})
    recipe.update(remaining_attempts=remaining, parent=lineage)
    if output.exists() or 'inputs' in (s.lower() for s in output.parts):
        raise ValueError('new_project_required')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.sweep-') as tmp:
        mesh = Path(tmp)/'passage.msh'
        sizing = dict(first_height_m=height, max_cells=cfg.max_cells)
        if isinstance(passage, Network):
            grid = mesh_junction(mesh, step, passage.ports, **sizing,
                                 **passage.model_dump(exclude={'ports','kind'}))
            ports = grid['geometry']['ports']
            recipe.update(diameter_m=min(v['diameter_m'] for v in ports.values() if v['kind']=='velocity-inlet'),
                          inlets={k:v['speed_m_s'] for k,v in ports.items() if v['kind']=='velocity-inlet'},
                          outlets={k:v['gauge_pressure_pa'] for k,v in ports.items() if v['kind']=='pressure-outlet'})
        elif isinstance(passage, Bend):
            frame = passage.frame
            grid = sweep_bend(mesh, **sizing, frame=frame,
                              **passage.model_dump(exclude={'kind','frame','speed_m_s','gauge_pressure_pa'}))
            diameter = 2*frame.depth_m*frame.width_m/(frame.depth_m+frame.width_m)
            recipe.update(diameter_m=diameter, inlets=dict(feed=passage.speed_m_s),
                          outlets=dict(discharge=passage.gauge_pressure_pa))
        else:
            grid = sweep_pipe(mesh, **sizing,
                              **passage.model_dump(exclude={'kind','speed_m_s','gauge_pressure_pa'}))
            recipe.update(diameter_m=passage.diameter_m, inlets=dict(feed=passage.speed_m_s),
                          outlets=dict(discharge=passage.gauge_pressure_pa))
        return register_flow(output, mesh, recipe, grid, cfg.resources.model_dump(exclude_none=True), files)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--step', type=Path)
    parser.add_argument('--prompt', type=Path, help='Also register the original task description')
    parser.add_argument('--parent', type=Path, help='Existing converged Run for measured y+ adaptation')
    print(json.dumps(prepare(**vars(parser.parse_args())), default=str, indent=2))
