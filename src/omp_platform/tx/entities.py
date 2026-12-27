"""Frozen multi-zone EntitySelector for boundaries, cell zones, and interfaces.

Entity groups allow engineering concepts (e.g. a vehicle body composed of multiple
wall zones, or a multi-blade rotor) to be referenced once across boundary setup,
measurements, conservation audits, and post-processing.

Safety invariant: wildcard / kind / exclusion selectors are ALWAYS resolved into
an explicit, sorted list of zone names and hashed (`resolved_sha256`) before
execution, so dry-run preview and spec-snapshot freeze the exact selected zones.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EntityGroupSpec(_Strict):
    """Declarative selector for a frozen group of Fluent boundary or region zones."""

    entity_type: Literal["boundary", "cell_zone", "interface"] = "boundary"
    roles: list[str] = Field(default_factory=list, max_length=128)
    zones: list[str] = Field(default_factory=list, max_length=256)
    kind: str | None = Field(default=None, min_length=1, max_length=64)
    name_pattern: str | None = Field(default=None, min_length=1, max_length=128)
    exclude: list[str] = Field(default_factory=list, max_length=128)
    require_nonempty: bool = True

    @model_validator(mode="after")
    def check_selector_nonempty(self) -> EntityGroupSpec:
        if not self.roles and not self.zones and self.kind is None and self.name_pattern is None:
            raise ValueError("entity group must specify at least one of roles, zones, kind, or name_pattern")
        return self


def _canonical_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def resolve_entity_group(
    group_name: str,
    selector: dict[str, Any] | EntityGroupSpec,
    *,
    boundaries: dict[str, dict[str, Any]],
    bindings: dict[str, dict[str, Any]] | None = None,
    regions: dict[str, Any] | None = None,
    region_bindings: dict[str, str] | None = None,
    interfaces: dict[str, dict[str, Any]] | None = None,
    available_zones: set[str] | None = None,
) -> dict[str, Any]:
    """Deterministically resolve one EntityGroupSpec into sorted zone names and roles."""
    spec = selector if isinstance(selector, EntityGroupSpec) else EntityGroupSpec.model_validate(selector)
    etype = spec.entity_type
    exclude_set = set(spec.exclude)

    # Build candidate universe: role -> (zone_name, kind)
    candidates: dict[str, tuple[str, str]] = {}
    if etype == "boundary":
        for role, bc in boundaries.items():
            zone = None
            if bindings and role in bindings and isinstance(bindings[role], dict):
                zone = bindings[role].get("zone")
            if not zone:
                zone = bc.get("zone") or role
            candidates[role] = (str(zone), str(bc.get("kind", "")))
    elif etype == "cell_zone":
        for role, reg in (regions or {}).items():
            if isinstance(reg, dict):
                zone = (region_bindings or {}).get(role) or reg.get("zone") or role
                kind = str(reg.get("kind", "fluid"))
            else:
                zone = (region_bindings or {}).get(role) or role
                kind = "fluid"
            candidates[role] = (str(zone), kind)
    elif etype == "interface":
        for role, iface in (interfaces or {}).items():
            zone = str(iface.get("zone") or role)
            kind = str(iface.get("kind", "interface"))
            candidates[role] = (zone, kind)

    matched_roles: set[str] = set()
    matched_zones: set[str] = set()

    # 1. Explicit roles
    for role in spec.roles:
        if role not in candidates:
            raise ValueError(f"entity_groups.{group_name}: unknown {etype} role {role!r}")
        z, _ = candidates[role]
        matched_roles.add(role)
        matched_zones.add(z)

    # 2. Explicit zone names
    known_zones = {z for z, _ in candidates.values()}
    zone_to_role = {z: r for r, (z, _) in candidates.items()}
    if len(zone_to_role) != len(candidates):
        raise ValueError(f"entity_groups.{group_name}: duplicate zone binding")
    if any(name in candidates and name in zone_to_role and zone_to_role[name] != name for name in exclude_set):
        raise ValueError(f"entity_groups.{group_name}: ambiguous role/zone exclusion")
    unknown_exclusions = exclude_set - candidates.keys() - known_zones - (available_zones or set())
    if unknown_exclusions:
        raise ValueError(f"entity_groups.{group_name}: unbound exclusions {sorted(unknown_exclusions)}")
    for zone in spec.zones:
        if available_zones is not None:
            if zone not in available_zones:
                raise ValueError(f"entity_groups.{group_name}: zone {zone!r} missing from live/mesh zones")
        elif known_zones and zone not in known_zones:
            raise ValueError(f"entity_groups.{group_name}: zone {zone!r} not bound in frozen spec")
        matched_zones.add(zone)
        if zone in zone_to_role:
            matched_roles.add(zone_to_role[zone])

    # 3. Filter-based selection (kind and/or name_pattern)
    if spec.kind is not None or spec.name_pattern is not None:
        pool: list[tuple[str | None, str, str | None]] = [
            (r, z, k) for r, (z, k) in candidates.items()
        ]
        if available_zones is not None and spec.kind is None:
            for z in sorted(available_zones - known_zones):
                pool.append((None, z, None))
        for r, z, k in pool:
            if spec.kind is not None and k != spec.kind:
                continue
            if spec.name_pattern is not None:
                pat = spec.name_pattern
                if not (fnmatch.fnmatchcase(z, pat) or (r is not None and fnmatch.fnmatchcase(r, pat))):
                    continue
            matched_zones.add(z)
            if r is not None:
                matched_roles.add(r)

    # 4. Apply exclusions (by role or zone name)
    final_zones = sorted(
        z
        for z in matched_zones
        if z not in exclude_set and (zone_to_role.get(z) not in exclude_set)
    )
    final_roles = sorted(
        r
        for r in matched_roles
        if r not in exclude_set and candidates[r][0] not in exclude_set
    )

    if spec.require_nonempty and not final_zones:
        raise ValueError(f"entity_groups.{group_name}: selector matched zero {etype} zones")

    record = {
        "group": group_name,
        "entity_type": etype,
        "roles": final_roles,
        "zones": final_zones,
    }
    record["resolved_sha256"] = _canonical_hash(record)
    return record


def resolve_entity_groups(
    entity_groups: dict[str, dict[str, Any] | EntityGroupSpec] | None,
    *,
    boundaries: dict[str, dict[str, Any]],
    bindings: dict[str, dict[str, Any]] | None = None,
    regions: dict[str, Any] | None = None,
    region_bindings: dict[str, str] | None = None,
    interfaces: dict[str, dict[str, Any]] | None = None,
    available_zones: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve all declared entity groups into a deterministically ordered dict."""
    if not entity_groups:
        return {}
    resolved: dict[str, dict[str, Any]] = {}
    for name in sorted(entity_groups):
        resolved[name] = resolve_entity_group(
            name,
            entity_groups[name],
            boundaries=boundaries,
            bindings=bindings,
            regions=regions,
            region_bindings=region_bindings,
            interfaces=interfaces,
            available_zones=available_zones,
        )
    return resolved
