"""Keep measured inventory alongside the editable graph, outside the strict IR."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from omp_platform.ir import CaseGraphSpec, compile_case_graph, precheck_case_graph
from omp_platform.ir.schema import BoundarySpec


class TopologyManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source_kind: Literal["mesh", "case", "case_data", "cad"]
    rel_path: str
    sha256: str
    data_rel_path: str | None = None
    data_sha256: str | None = None
    dimension: Literal[2, 3] | None = None
    coord_unit: str = "unknown"
    bbox_raw: dict[str, list[float]] | None = None
    cell_count: int | None = None
    zones: dict[str, str] = {}
    regions: dict[str, str] = {}
    boundaries: dict[str, str] = {}
    interfaces: list[str] = []
    periodic_pairs: dict[str, str] = {}
    connectivity: dict[str, list[str]] = {}
    entities: dict[str, int] = {}
    normal_stats: dict = {}
    optional_kernels: dict[str, bool] = {}
    detected_unit: str | None = None
    hazards: list[str] = []
    missing_facts: list[str] = []
    kernel_used: str


def input_reference(path: Path) -> str:
    for parent in path.parents:
        if parent.name.casefold() == "inputs":
            return path.relative_to(parent.parent).as_posix()
    return path.name


def discover_case_input(input_path, *, declared_unit=None, data_path=None) -> TopologyManifest:
    from .cad_introspect import introspect_cad
    from .cff_introspect import introspect_cff

    path = Path(input_path)
    if path.name.lower().endswith((".msh.h5", ".cas.h5", ".msh")):
        return introspect_cff(path, declared_unit=declared_unit, data_path=data_path)
    if data_path is not None:
        raise ValueError("data_requires_case")
    return introspect_cad(path, declared_unit=declared_unit)


def _merge(target: dict, patch: dict) -> None:
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = deepcopy(value)


def _skeleton(manifest: TopologyManifest) -> dict:
    source = manifest.model_dump(include={
        "rel_path", "sha256", "dimension", "coord_unit", "data_rel_path", "data_sha256",
    }, exclude_none=True)
    source["kind"] = manifest.source_kind
    regions = {z: dict(kind=k, zone=z) for z, k in manifest.regions.items()}
    boundaries = {
        z: dict(kind=k, zone=z) for z, k in manifest.boundaries.items()
        if k not in {"interface", "periodic", "periodic-shadow", "wall-shadow"}
    }
    return dict(source=source, topology=dict(regions=regions), boundaries=boundaries)


_REQUIRE_VALUES = ("velocity-inlet", "mass-flow-inlet", "pressure-inlet", "pressure-outlet", "pressure-far-field")


def _missing_fields(draft: dict) -> list[str]:
    missing = []
    source = draft.get("source")
    if draft.get("confirmed") is not True:
        missing.append("confirmed")
    if not isinstance(source, dict) or source.get("coord_unit", "unknown") == "unknown":
        missing.append("source.coord_unit")
    if not draft.get("materials"):
        missing.append("materials")
    boundaries = draft.get("boundaries", {})
    if isinstance(boundaries, dict):
        for role, bc in boundaries.items():
            if isinstance(bc, dict) and bc.get("kind") in _REQUIRE_VALUES and not bc.get("values"):
                missing.append(f"boundaries.{role}.values")
    return missing


def _replace_placeholders(bindings, inventory, *, replaceable=None):
    """An explicit role may replace a bare zone template, never another configured role."""
    if not isinstance(bindings, dict) or not isinstance(inventory, dict):
        return
    for role, entry in list(bindings.items()):
        if not isinstance(entry, dict):
            continue
        zone = entry.get("zone")
        if isinstance(zone, str) and zone != role and zone in inventory:
            if replaceable is not None and zone not in replaceable:
                continue
            if bindings.get(zone) == {"zone": zone, "kind": inventory[zone]}:
                del bindings[zone]


def _replay_aliases(patch, inventory, zones):
    """Limit a previous skeleton to the specific aliases requested this time."""
    declared = patch.get("boundaries")
    if not isinstance(declared, dict):
        return set()
    aliases = set()
    for role, entry in declared.items():
        if not role or not isinstance(entry, dict):
            continue
        zone = entry.get("zone")
        if not isinstance(zone, str) or zone not in zones or zone in declared:
            continue
        if entry.get("kind") != inventory.get(zone):
            continue
        try:
            boundary = BoundarySpec.model_validate(entry)
        except ValidationError:
            continue
        if boundary.kind not in _REQUIRE_VALUES or boundary.values:
            aliases.add(zone)
    return aliases


def compose_case_graph_spec(manifest: TopologyManifest | dict | None = None, *,
                            base_spec: dict | None = None, patch: dict | None = None,
                            compile: bool = False, resume: bool = False,
                            automatic: set[str] | None = None) -> dict:
    """Merge the graph, updating the caller's set of untouched discovery placeholders."""
    draft = {"schema_version": 4}
    evidence = {}
    if automatic is None:
        automatic = set()
    if manifest is not None:
        manifest = TopologyManifest.model_validate(manifest)
        skeleton = _skeleton(manifest)
        evidence = skeleton["source"].copy()
        if not resume:
            draft.update(skeleton)
            explicit = (base_spec or {}).get("boundaries", {})
            if isinstance(explicit, dict):
                automatic.update(skeleton["boundaries"].keys() - explicit.keys())
    _merge(draft, base_spec or {})
    inventory = draft.pop("discovered_zones", None)
    supplied = draft.pop("connectivity", None)
    connectivity = None
    errors = []
    if manifest is not None:
        if inventory is not None and inventory != manifest.zones:
            errors.append("discovered_zones mismatch")
        inventory = manifest.zones
        if manifest.source_kind != "cad":
            connectivity = manifest.connectivity
    elif inventory is not None:
        errors.append("discovered_zones requires verified discovery")
        inventory = None
    if supplied is not None and supplied != connectivity:
        errors.append("connectivity mismatch")
    patch = patch or {}
    readonly = ("discovered_zones", "connectivity")
    errors.extend(f"{key} is read-only" for key in readonly if key in patch)
    _merge(draft, {k: v for k, v in patch.items() if k not in readonly})
    source = draft.get("source")
    if isinstance(source, dict):
        for key in ("kind", "sha256", "rel_path", "dimension", "data_rel_path", "data_sha256"):
            if key in evidence and source.get(key) != evidence[key]:
                errors.append(f"source mismatch: {key}")
                source[key] = evidence[key]
    elif evidence:
        errors.append("source must be an object")
        draft["source"] = evidence

    boundaries = draft.get("boundaries")
    if isinstance(boundaries, dict):
        # A bare declaration can be byte-identical to the discovery skeleton.
        # Once touched it belongs to the caller, even on later empty patches.
        declared = patch.get("boundaries", {})
        automatic.difference_update(declared)
        _replace_placeholders(boundaries, inventory, replaceable=automatic)
        defaults = draft.get("boundary_defaults")
        for zone in automatic.copy():
            kind = (inventory or {}).get(zone)
            if boundaries.get(zone) != {"zone": zone, "kind": kind}:
                automatic.remove(zone)
            elif kind in ("wall", "symmetry") and isinstance(defaults, dict) and defaults.get(kind):
                del boundaries[zone]
                automatic.remove(zone)
    else:
        automatic.clear()
    topology = draft.get("topology")
    if isinstance(topology, dict):
        _replace_placeholders(topology.get("regions"), inventory)
    missing = _missing_fields(draft)
    summary = {}
    try:
        spec = CaseGraphSpec.model_validate(draft)
        if compile and not missing and not errors:
            snapshot = compile_case_graph(draft, discovered_zones=inventory, connectivity=connectivity)
            summary["compiled"] = {key: snapshot[key] for key in (
                "spec_sha256", "physical_sha256", "binding_sha256", "mutation_tier", "plan",
            )}
        else:
            precheck_case_graph(spec, discovered_zones=inventory, connectivity=connectivity)
    except ValidationError as exc:
        for issue in exc.errors(include_input=False, include_url=False):
            field = ".".join(map(str, issue["loc"]))
            if issue["type"] in ("missing", "too_short"):
                missing.append(field)
            errors.append(f"{field}: {issue['msg']}")
    except ValueError as exc:
        errors.append(str(exc))
    missing = list(dict.fromkeys(missing))
    if inventory is not None:
        draft["discovered_zones"] = deepcopy(inventory)
    if connectivity is not None:
        draft["connectivity"] = deepcopy(connectivity)
    reported = {error.partition(":")[0] for error in errors}
    errors.extend(f"required: {key}" for key in missing if key not in reported)
    return dict(draft=draft, missing_facts=missing, clarifications_needed=missing.copy(),
                ready_to_compile=not errors, precheck_errors=errors, **summary)
