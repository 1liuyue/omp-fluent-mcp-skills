"""Pure v4 mesh planning. Source coordinates have units, IR length fields are SI.

The caller pins a canonical Meshing tree digest. Nodes follow ApiNode with a
stage and optional additional effects (canonical MeshIntent paths). The
dispatcher only receives frozen, validated leaf writes after full preflight.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from fnmatch import fnmatchcase
from types import MappingProxyType

from ..ir import MeshIntentSpec, SourceSpec
from ..verdicts import MECHANICAL_MAX_VERDICT
from .h5_audit import MESH_PROFILES, MeshProfile, evaluate_mesh_quality


class MeshError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(map(_freeze, value))
    return value


def _canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=lambda obj: dict(obj) if isinstance(obj, Mapping) else asdict(obj),
    )


def mesh_digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class MeshCompilePlan:
    schema_version: int
    ir_digest: str
    backend: str
    dimension: int
    units: str
    operations: tuple[Mapping, ...]
    quality_gate: MeshProfile
    zones: Mapping[str, str]
    api_tree_digest: str | None
    protected: Mapping
    plan_digest: str


_FORBIDDEN = re.compile(r"file|parallel|tui|scheme|command|udf|script|directory", re.IGNORECASE)
_QUALITY = re.compile(r"quality|checkmesh|meshcheck|skewness|orthogonal|maxcells|cellbudget")
_OWNED = {
    "source",
    "units",
    "unit",
    "coordunit",
    "lengthunit",
    "scale",
    "scaletom",
    "dimension",
    "domain",
    "domainextraction",
    "extraction",
    "region",
    "regions",
    "regionrules",
    "extractregions",
    "discarddeadzones",
    "capping",
    "zones",
    "sizing",
    "globalsizing",
    "globalsize",
    "localsizing",
    "minsize",
    "maxsize",
    "mincellsizem",
    "maxcellsizem",
    "minsizem",
    "maxsizem",
    "curvatureangledeg",
    "cellspergap",
    "local",
    "boundarylayers",
    "boundarylayer",
    "firstheightm",
    "layers",
    "growthrate",
    "targetyplus",
    "meshintent",
    "mesh",
    "meshing",
    "settings",
    "geometry",
    "lengthunits",
    "scaling",
    "global",
    "size",
    "elementsize",
    "maxcellsize",
    "mincellsize",
    "firstheight",
    "boundarylayercontrols",
    "prism",
    "prisms",
    "inflation",
    "growth",
    "extract",
    "planardepthm",
    "referencedepthm",
    "twodimspace",
}


def _path(raw):
    if isinstance(raw, (list, tuple)) and all(isinstance(s, str) for s in raw):
        raw = ".".join(raw)
    if not isinstance(raw, str) or _FORBIDDEN.search(raw.replace("_", "")):
        raise MeshError("S6_FORBIDDEN_PATH")
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z][a-zA-Z0-9_]*)*", raw):
        raise MeshError("S6_FORBIDDEN_PATH")
    return raw


def _scan_keys(value):
    if isinstance(value, Mapping):
        for key, child in value.items():
            _path(key)
            _scan_keys(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _scan_keys(child)


def _guard_effect(raw):
    parts = _path(raw).lower().replace("_", "").split(".")
    if any(_QUALITY.search(s) for s in parts):
        raise MeshError("S6_QUALITY_OVERRIDE")
    # Namespace roots may be traversed but never replaced.
    while len(parts) > 1 and parts[0] in {"settings", "mesh", "meshing", "meshintent"}:
        parts.pop(0)
    if _OWNED.intersection(parts):
        raise MeshError("S6_SHADOWED_FIELD")


def _check_value(node, value):
    kind = node.get("node_type", "")
    if not isinstance(kind, str):
        raise MeshError("S6_UNKNOWN_OPERATION")
    types = {
        "boolean": bool,
        "bool": bool,
        "integer": int,
        "int": int,
        "real": float,
        "float": float,
        "string": str,
        "str": str,
    }
    expected = types.get(kind.removesuffix("list"))
    items = value if kind.endswith("list") else [value]
    if not isinstance(items, list) or not items:
        raise MeshError("S6_INVALID_VALUE")
    for item in items:
        if type(item) is not expected:
            raise MeshError("S6_INVALID_VALUE")
        if expected in (int, float):
            low, high = node.get("min_value"), node.get("max_value")
            if (
                not math.isfinite(item)
                or (low is not None and item < low)
                or (high is not None and item > high)
            ):
                raise MeshError("S6_INVALID_VALUE")
        allowed = node.get("allowed_values")
        if allowed is not None and not any(type(item) is type(v) and item == v for v in allowed):
            raise MeshError("S6_INVALID_ENUM")


def preflight_native_ops(backend, operations, *, api_tree=None, api_tree_digest=None):
    if not operations:
        return ()
    if backend not in ("fluent-watertight", "fluent-ftm"):
        raise MeshError("MESH_CAPABILITY_UNSUPPORTED")
    try:
        # Take one snapshot so validation cannot observe a different tree than the pin.
        snapshot = _canonical(api_tree)
    except (TypeError, ValueError) as exc:
        raise MeshError("S6_API_TREE_MISMATCH") from exc
    if not isinstance(api_tree, Mapping) or hashlib.sha256(snapshot.encode()).hexdigest() != api_tree_digest:
        raise MeshError("S6_API_TREE_MISMATCH")
    api_tree = json.loads(snapshot)
    if api_tree.get("backend", backend) != backend:
        raise MeshError("MESH_CAPABILITY_UNSUPPORTED")
    nodes = api_tree.get("nodes", {})
    if not isinstance(nodes, dict) or not all(isinstance(n, dict) for n in nodes.values()):
        raise MeshError("S6_UNKNOWN_OPERATION")
    batch = []
    for op in operations:
        _scan_keys(op)
        if not isinstance(op, Mapping) or set(op) != {"stage", "path", "value"}:
            raise MeshError("S6_UNKNOWN_OPERATION")
        stage, path = _path(op["stage"]), _path(op["path"])
        _guard_effect(path)
        _guard_effect(stage)
        node = nodes.get(path)
        if not node or node.get("stage") != stage:
            raise MeshError("S6_UNKNOWN_OPERATION")
        # A parent write also affects every child, including aliased fields.
        for child, metadata in nodes.items():
            if child.startswith(path + "."):
                _guard_effect(child)
                for effect in metadata.get("effects", []):
                    _guard_effect(effect)
        if any(child.startswith(path + ".") for child in nodes):
            raise MeshError("S6_UNKNOWN_OPERATION")
        if node.get("read_only") is not False or any(
            nodes.get(path[: match.start()], {}).get("read_only") is True
            for match in re.finditer(r"\.", path)
        ):
            raise MeshError("S6_READ_ONLY")
        effects = node.get("effects", [])
        if not isinstance(effects, list):
            raise MeshError("S6_UNKNOWN_OPERATION")
        for effect in effects:
            _guard_effect(effect)
        _check_value(node, op["value"])
        batch.append(_freeze({"op": "native", "stage": stage, "path": path, "value": op["value"]}))
    return tuple(batch)


def dispatch_native_ops(backend, operations, apply, **qualification):
    batch = preflight_native_ops(backend, operations, **qualification)
    for op in batch:
        apply(op)


def _map_regions(intent, discovered):
    result = {}
    for name, role in sorted(discovered.items()):
        matches = {r.action for r in intent.region_rules if fnmatchcase(name, r.pattern)}
        if len(matches) > 1 or not name or not isinstance(role, str) or not role.strip():
            raise MeshError("MESH_REGION_AMBIGUOUS")
        action = next(iter(matches), role)
        if action == "unknown":
            candidates = set(re.split("[^a-z]+", name.lower())) & {
                "inlet",
                "outlet",
                "wall",
                "fluid",
                "solid",
                "symmetry",
                "interface",
            }
            if len(candidates) != 1:
                raise MeshError("MESH_REGION_AMBIGUOUS")
            (action,) = candidates
        if action == "discard" or (action == "dead" and intent.discard_dead_zones):
            if intent.backend == "external-import":
                raise MeshError("MESH_CAPABILITY_UNSUPPORTED")
            continue
        result[name] = action
    return result


def _check_recipe(recipe, backend, source, scale):
    method_backend = {
        "fluent-watertight-polyhexcore": (
            "fluent-ftm" if recipe.workflow_type == "Fault-tolerant Meshing" else "fluent-watertight"
        ),
        "gmsh-hxt-bl-poly": "gmsh",
        "external-mesh-import": "external-import",
    }[recipe.method]
    if (
        backend != method_backend
        or source.dimension != 3
        or recipe.workflow_tasks
        or recipe.part_management is not None
        or recipe.scale_to_m not in (None, scale)
    ):
        raise MeshError("MESH_CAPABILITY_UNSUPPORTED")
    if backend == "external-import":
        if (
            recipe.refinements
            or recipe.min_size_m
            or recipe.max_size_m
            or recipe.first_height_m
            or recipe.growth
            or recipe.layers
            or recipe.drop_zone_prefixes
            or recipe.auto_mesh_interfaces
            or recipe.slit_solid_interiors
            or recipe.periodic_boundaries
        ):
            raise MeshError("MESH_CAPABILITY_UNSUPPORTED")
        if source.cell_count and source.cell_count > recipe.max_cells:
            raise MeshError("MESH_CELL_BUDGET_EXCEEDED")


def compile_mesh_intent(
    intent: MeshIntentSpec,
    source: SourceSpec,
    *,
    api_tree=None,
    api_tree_digest=None,
    discovered_zones=None,
    profile=None,
) -> MeshCompilePlan:
    raw = intent.model_dump()
    src = source.model_dump()
    source = SourceSpec.model_validate(src)
    native = preflight_native_ops(
        intent.backend, raw["native_meshing_ops"], api_tree=api_tree, api_tree_digest=api_tree_digest
    )
    intent = MeshIntentSpec.model_validate(raw)
    backend = intent.backend
    external = backend == "external-import"
    ftm = backend == "fluent-ftm"
    scale = {"m": 1.0, "mm": 0.001, "in": 0.0254}[source.coord_unit]
    if source.kind not in (("mesh", "case", "case_data") if external else ("cad",)):
        raise MeshError("MESH_SOURCE_MISMATCH")
    recipe = intent.recipe
    if recipe:
        # Never smuggle unqualified legacy task trees through a high-level plan.
        _check_recipe(recipe, backend, source, scale)
        if (intent.sizing and (recipe.min_size_m or recipe.max_size_m or recipe.refinements)) or (
            intent.boundary_layers and (recipe.first_height_m or recipe.layers or recipe.growth)
        ):
            raise MeshError("S6_SHADOWED_FIELD")
        if profile and profile != recipe.profile:
            raise MeshError("MESH_PROFILE_MISMATCH")
        profile = recipe.profile
    gate = MESH_PROFILES[profile or ("ftm-dirty-geometry" if ftm else "internal-steady-rans")]
    gate = MeshProfile(**asdict(gate))
    zones = _map_regions(intent, discovered_zones or {})
    if ftm and not zones:
        raise MeshError("MESH_EXPECTED_REGIONS_REQUIRED")
    protected = {
        "units": "m",
        "dimension": source.dimension,
        "scale_to_m": scale,
        "quality_gate": asdict(gate),
        "zones": zones,
        "region_rules": raw["region_rules"],
    }
    ops = [
        {
            "op": "validate_source",
            "sha256": source.sha256,
            "coord_unit": source.coord_unit,
            "scale_to_m": scale,
            "dimension": source.dimension,
        }
    ]
    if source.dimension == 2:
        planar = {k: src[k] for k in ("two_dim_space", "planar_depth_m", "reference_depth_m")}
        protected.update(planar)
        ops[0].update(planar)
    if recipe:
        protected["recipe"] = raw["recipe"]
        ops.append({"op": "recipe_constraints", "recipe": raw["recipe"]})
    if external:
        if (
            intent.sizing
            or intent.capping
            or intent.boundary_layers
            or intent.domain_extraction not in ("direct_fluid", "multi_region_assembly")
            or any(r.action == "discard" for r in intent.region_rules)
        ):
            raise MeshError("MESH_CAPABILITY_UNSUPPORTED")
        ops.append({"op": "map_roles", "zones": zones, "rules": raw["region_rules"], "remesh": False})
    else:
        if ftm:
            ops.extend(
                [
                    {"op": "repair", "strategy": "heal_gaps_and_intersections"},
                    {"op": "wrap", "preserve_regions": True},
                ]
            )
        for name, cap in sorted(raw["capping"].items()):
            ops.append(dict(op="cap", name=name, **cap))
        ops.append(
            {
                "op": "extract_regions",
                "mode": intent.domain_extraction,
                "discard_dead_zones": intent.discard_dead_zones,
                "rules": raw["region_rules"],
            }
        )
        if ftm:
            ops.append({"op": "verify_regions", "expected": zones, "count": len(zones)})
        protected.update(
            {
                k: raw[k]
                for k in ("domain_extraction", "discard_dead_zones", "capping", "sizing", "boundary_layers")
            }
        )
        if intent.sizing:
            sizing = raw["sizing"]
            ops.append(
                {
                    "op": "global_sizing",
                    "min_size_m": sizing["min_size_m"],
                    "max_size_m": sizing["max_size_m"],
                }
            )
            for key in ("curvature_angle_deg", "cells_per_gap"):
                if sizing[key] is not None:
                    ops.append({"op": key, "value": sizing[key]})
            ops.extend(dict(op="local_sizing", **item) for item in sizing["local"])
        walls = set()
        for layer in raw["boundary_layers"]:
            for wall in layer["walls"]:
                if wall in walls:
                    raise MeshError("MESH_WALL_AMBIGUOUS")
                walls.add(wall)
            ops.append(dict(op="boundary_layer", **layer))
        ops.extend(native)
        ops.append({"op": "generate", "backend": backend, "dimension": source.dimension})
    ops.append({"op": "quality_check", "profile": gate.name})
    payload = {
        "schema_version": 1,
        "ir_digest": mesh_digest([src, raw]),
        "backend": backend,
        "dimension": source.dimension,
        "units": "m",
        "operations": ops,
        "quality_gate": gate,
        "zones": zones,
        "api_tree_digest": api_tree_digest if native else None,
        "protected": protected,
    }
    return MeshCompilePlan(**_freeze(payload), plan_digest=mesh_digest(payload))


def verify_post_meshing_readback(plan: MeshCompilePlan, readback: Mapping, metrics: Mapping):
    """Require a complete canonical projection of the protected fields."""
    try:
        matches = _canonical(plan.protected) == _canonical(readback)
    except (TypeError, ValueError):
        matches = False
    if not matches:
        raise MeshError("MESH_NATIVE_READBACK_DRIFT")
    if not isinstance(metrics, Mapping):
        raise MeshError("MESH_QUALITY_FAILED")
    if "recipe" in plan.protected:
        count = metrics.get("cell_count")
        if type(count) is not int or not 0 < count <= plan.protected["recipe"]["max_cells"]:
            raise MeshError("MESH_CELL_BUDGET_UNVERIFIED")
    gate = evaluate_mesh_quality(metrics, profile=plan.quality_gate)
    if gate["overall_verdict"] != MECHANICAL_MAX_VERDICT:
        raise MeshError("MESH_QUALITY_FAILED")
    return gate
