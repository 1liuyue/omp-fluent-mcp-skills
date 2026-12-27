"""Versioned projections of frozen physical intent and concrete mesh bindings."""
from __future__ import annotations

import hashlib
import json

PHYSICAL_PROJECTION_VERSION = 2


def canonical_digest(value: dict) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def physical_intent(spec: dict, *, projection_version: int = PHYSICAL_PROJECTION_VERSION) -> dict:
    """Project normalized data to physical roles. Version 1 is for archived digests only."""
    if type(projection_version) is not int or projection_version not in (1, 2):
        raise ValueError('unknown physical projection version')
    version = spec.get('schema_version', 1)
    physical = {k: v for k, v in spec.items() if k not in {'title', 'project_slug', 'resource_limits', 'bindings', 'mesh'}}
    if version == 3:
        physical.pop('region_bindings')
        physical.pop('mesh_profile', None)
        physical.pop('execution', None)
        physical.pop('interface_bindings')
    if version in (2, 3):
        # Study provenance is attached after normalization. The applied values are already in the spec.
        physical.pop('study_point', None)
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
    bindings = {k: spec[k] for k in ('source', 'bindings', 'region_bindings', 'interface_bindings',
                                     'entity_groups', 'resolved_entity_groups') if k in spec}
    if 'periodic_pairs' in spec:
        bindings['periodic_pairs'] = {
            role: {k: pair[k] for k in ('zone', 'shadow_zone')}
            for role, pair in spec['periodic_pairs'].items()
        }
    bindings['targets'] = {k: v['zones'] for k, v in spec.get('measurements', {}).items()}
    return canonical_digest(bindings)


def normalized_identity(spec: dict, physical: dict) -> dict:
    """Record the projection used to compare this normalized specification."""
    result = dict(physical_sha256=canonical_digest(physical))
    if spec.get('schema_version') in (2, 3):
        result.update(physical_projection_version=PHYSICAL_PROJECTION_VERSION,
                      binding_sha256=binding_digest(spec))
    return result


def identity_fields(snapshot: dict) -> dict:
    """Keep legacy receipts readable without inventing a binding for an old run."""
    return dict(physical_sha256=snapshot.get('physical_sha256'),
                physical_projection_version=snapshot.get('physical_projection_version', 1),
                binding_sha256=snapshot.get('binding_sha256'))


def verify_identity(snapshot: dict) -> None:
    """Check versioned digests using only the stored normalized spec, after checking the file anchor."""
    spec = snapshot['spec']
    legacy = 'physical_projection_version' not in snapshot
    version = snapshot.get('physical_projection_version', 1)
    if version == 1:
        if 'binding_sha256' in snapshot:
            raise ValueError('unexpected legacy binding digest')
        if legacy and spec.get('schema_version', 1) == 1:
            return  # Original unversioned project format predates the two projections.
    elif version == 2:
        if spec.get('schema_version') not in (2, 3) or snapshot.get('binding_sha256') != binding_digest(spec):
            raise ValueError('binding digest mismatch')

    physical = physical_intent(spec, projection_version=version)
    expected = snapshot.get('physical_sha256')
    if expected == canonical_digest(physical):
        return
    # Before figure plans were separated, the frozen digest included the figures list.
    if legacy and 'figures' in spec and expected == canonical_digest(dict(physical, figures=spec['figures'])):
        return
    raise ValueError('physical digest mismatch')
