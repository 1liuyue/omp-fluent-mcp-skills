"""Version dispatch and backwards-compatible public v2 schema."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from .entities import EntityGroupSpec
from .expressions import NamedExpression
from .measurements import MeasurementSpec, ReferenceValuesSpec
from .single_fluid import normalize_single
from .spec_fields import (
    ALLOWED_INSERT_COMMANDS, ALLOWED_WORKFLOW_TASKS, Acceptance, Boundary, FigureStyle,
    Material, MeshRecipe, Mixture, Monitor, Observable, PeriodicRecoveryStep, Physics,
    Quantity, Resources, SizingBox, Solution, Source, Stage, StageBoundaryUpdate,
    SutherlandViscosity, TransientMonitorSpec, _Strict, validate_workflow_tasks,
)


class SimulationSpec(_Strict):
    schema_version: Literal[2]
    project_slug: str | None = None
    title: str | None = None
    source: Source
    mesh: MeshRecipe | None = None
    physics: Physics
    materials: dict[str, Material | Mixture] = Field(min_length=1, max_length=1)
    solution: Solution | None = None
    figures: list[Literal['contour_2d', 'geometry_locator_sections', 'multi_branch_shared_colorbar', 'boundary_layer_yplus_panel']] | None = None
    figure_style: FigureStyle | None = None
    regions: dict[str, str] = Field(min_length=1)
    boundaries: dict[str, Boundary] = Field(min_length=1)
    named_expressions: dict[str, NamedExpression] = Field(default_factory=dict, max_length=64)
    entity_groups: dict[str, EntityGroupSpec] = Field(default_factory=dict)
    reference_values: ReferenceValuesSpec | None = None
    measurements: dict[str, MeasurementSpec] = Field(default_factory=dict)
    characteristic_length: Quantity
    acceptance: Acceptance
    resources: Resources
    confirmed: bool
    origin: str = Field(min_length=1)

    def normalize(self) -> dict:
        return normalize_single(self)


def normalize_project(raw: dict) -> tuple[dict, dict]:
    version = raw.get('schema_version', 1)
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError('schema_version must be 1, 2 or 3')
    if version == 3:
        from .regional_spec import RegionalSpec
        spec = RegionalSpec.model_validate(raw).normalize()
    elif version == 2:
        spec = SimulationSpec.model_validate(raw).normalize()
    else:
        if raw.keys() & {'materials', 'regions', 'interfaces', 'sources', 'metrics'}:
            raise ValueError('schema_version: regional specifications require an explicit supported version')
        spec = raw
    return spec, physical_intent(spec)


def physical_intent(spec: dict, *, projection_version: int = 2) -> dict:
    """Project normalized data to physical roles. Version 1 is for archived digests only."""
    if projection_version not in (1, 2):
        raise ValueError('unknown physical projection version')
    version = spec.get('schema_version', 1)
    physical = {k: v for k, v in spec.items() if k not in {'title', 'project_slug', 'resource_limits', 'bindings', 'mesh'}}
    if version == 3:
        physical.pop('region_bindings')
        physical.pop('mesh_profile', None)
        physical.pop('execution', None)
        physical.pop('interface_bindings')
    if version in (2, 3):
        physical.pop('figure_style', None)
        physical.pop('figures', None)
        physical['source'] = {k: v for k, v in spec['source'].items() if k in ('dimension', 'planar_depth_m')}
        if projection_version == 2:
            # Selection syntax and hashes identify the concrete mesh. Only the
            # selected role set, type and measured quantities define the intent.
            if 'periodic_pairs' in spec:
                physical['periodic_pairs'] = {
                    key: {k: v for k, v in pair.items() if k not in ('zone', 'shadow_zone')}
                    for key, pair in spec['periodic_pairs'].items()
                }
            if 'resolved_entity_groups' in spec:
                groups = {}
                for name, target in spec['resolved_entity_groups'].items():
                    if len(target['zones']) != len(target['roles']):
                        raise ValueError(f'entity_groups.{name}: physical role binding incomplete')
                    groups[name] = dict(entity_type=target['entity_type'], roles=sorted(target['roles']))
                physical.pop('entity_groups', None)
                physical['resolved_entity_groups'] = groups
            if 'measurements' in spec:
                measurements = {}
                for name, target in spec['measurements'].items():
                    item = {k: v for k, v in target.items() if k != 'zones'}
                    if 'roles' in item:
                        item['roles'] = sorted(item['roles'])
                    measurements[name] = item
                physical['measurements'] = measurements
    return physical


def binding_digest(spec: dict) -> str:
    """Bind the source, selectors and concrete targets independently of physical equivalence."""
    import hashlib
    import json
    bindings = {k: spec[k] for k in ('source', 'bindings', 'region_bindings', 'interface_bindings', 'periodic_pairs',
                                     'entity_groups', 'resolved_entity_groups') if k in spec}
    bindings['targets'] = {k: v['zones'] for k, v in spec.get('measurements', {}).items()}
    return hashlib.sha256(json.dumps(bindings, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
