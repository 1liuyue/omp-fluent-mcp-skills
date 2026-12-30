"""Versioned projections of frozen physical intent and concrete mesh bindings."""
from __future__ import annotations

import hashlib
import json

PHYSICAL_PROJECTION_VERSION = 2


def canonical_digest(value: dict) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _graph_projections(spec: dict) -> tuple[dict, dict]:
    """Separate v4 role semantics from selectors, input files and mesh names."""
    if type(spec.get("schema_version")) is not int or spec["schema_version"] != 4:
        raise ValueError("expected_case_graph_v4")
    top = spec['topology']
    physical = {k: v for k, v in spec.items() if k not in {
        'title', 'project_slug', 'figures', 'resources', 'origin', 'confirmed',
        'mesh_intent', 'study_point', 'observations', 'acceptance', 'resolved_entity_groups',
    }}
    physical['source'] = {k: v for k, v in spec['source'].items() if k in (
        'dimension', 'two_dim_space', 'planar_depth_m', 'reference_depth_m', 'integral_scale',
    )}
    bindings = {k: spec[k] for k in ('source', 'mesh_intent', 'resolved_entity_groups') if k in spec}
    bindings['entity_groups'] = top.get('entity_groups', {})
    physical['topology'] = {k: v for k, v in top.items() if k != 'entity_groups'}
    for name, fields in (
        ('regions', ('zone',)), ('interfaces', ('zones',)),
        ('periodic_pairs', ('zone', 'shadow_zone')),
        ('boundaries', ('zone',)), ('expanded_boundaries', ('zone',)),
    ):
        is_boundary = name in ('boundaries', 'expanded_boundaries')
        items = (spec if is_boundary else top).get(name, {})
        bindings[name] = {role: {k: item[k] for k in fields if k in item} for role, item in items.items()}
        target = physical if is_boundary else physical['topology']
        # Generated roles contain concrete zone names. Their templates already
        # carry the physical intent, so project their values as a multiset.
        values = {role: {k: v for k, v in item.items() if k not in fields} for role, item in items.items()}
        if name == 'expanded_boundaries':
            generated = [values.pop(role) for role in items if role.startswith('@default:')]
            physical['default_instances'] = sorted(generated, key=canonical_digest)
        target[name] = values
    return physical, bindings


def physical_intent(spec: dict, *, projection_version: int = PHYSICAL_PROJECTION_VERSION) -> dict:
    if type(projection_version) is not int or projection_version != PHYSICAL_PROJECTION_VERSION:
        raise ValueError("unknown physical projection version")
    return _graph_projections(spec)[0]


def binding_digest(spec: dict) -> str:
    return canonical_digest(_graph_projections(spec)[1])


def normalized_identity(spec: dict, physical: dict) -> dict:
    return dict(physical_sha256=canonical_digest(physical),
                physical_projection_version=PHYSICAL_PROJECTION_VERSION,
                binding_sha256=binding_digest(spec))


def identity_fields(snapshot: dict) -> dict:
    fields = {key: snapshot.get(key) for key in (
        "physical_sha256", "physical_projection_version", "binding_sha256")}
    if snapshot.get("spec", {}).get("schema_version") in (2, 3):
        fields["physical_projection_version"] = snapshot.get("physical_projection_version", 1)
    return fields


def control_digest(spec: dict) -> str:
    """Project naming and presentation do not change an M0 control experiment."""
    return canonical_digest({k: v for k, v in spec.items() if k not in ("project_slug", "title")})


def _archived_physical(spec, version, projection_version):
    """Reconstruct only the recorded JSON projection for receipt verification."""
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


def _archived_binding(spec: dict) -> str:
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


def _verify_archived(snapshot, version):
    spec = snapshot["spec"]
    if "topology" in spec or "bindings" not in spec or not isinstance(spec["bindings"], dict):
        raise ValueError("invalid archived specification")
    projection = snapshot.get("physical_projection_version", 1)
    if type(projection) is not int or projection not in (1, 2):
        raise ValueError("unknown archived projection")
    if projection == 1:
        if "binding_sha256" in snapshot:
            raise ValueError("unexpected archived binding")
    elif snapshot.get("binding_sha256") != _archived_binding(spec):
        raise ValueError("archived binding mismatch")
    physical = _archived_physical(spec, version, projection)
    expected = snapshot["physical_sha256"]
    if canonical_digest(physical) == expected:
        return
    if ("physical_projection_version" not in snapshot and "figures" in spec
            and canonical_digest(dict(physical, figures=spec["figures"])) == expected):
        return
    raise ValueError("archived physical digest mismatch")


def verify_identity(snapshot: dict) -> None:
    spec = snapshot["spec"]
    version = spec.get("schema_version")
    if type(version) is int and version in (2, 3):
        return _verify_archived(snapshot, version)
    if "schema_version" not in spec and snapshot.get("scope") == "controls":
        if control_digest(spec) != snapshot["physical_sha256"]:
            raise ValueError("control digest mismatch")
        return
    if snapshot.get("binding_sha256") != binding_digest(spec):
        raise ValueError("binding digest mismatch")
    physical = physical_intent(spec, projection_version=snapshot.get("physical_projection_version"))
    if snapshot.get("physical_sha256") != canonical_digest(physical):
        raise ValueError("physical digest mismatch")
