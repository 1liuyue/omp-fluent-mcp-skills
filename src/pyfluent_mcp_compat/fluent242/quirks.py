"""Version seams and host-local observations, independent of licensing."""
from __future__ import annotations

import hashlib
import os
import platform
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from omp_platform.spec_identity import canonical_digest
from .api_tree import ApiTreeV2

if TYPE_CHECKING:
    from ..profile import FluentProfileSpec


class VersionQuirkPlugin(Protocol):
    """Only explicit per-call registrations can opt into a different family."""

    def resolve_profile(self, product_version: str, service_pack: int) -> FluentProfileSpec: ...


def root_digest(ansys_root: str | Path | None) -> str:
    if not ansys_root:
        return "unavailable"
    normalized = os.path.normcase(str(Path(ansys_root).resolve()))
    return hashlib.sha256(normalized.encode()).hexdigest()


def compute_host_fingerprint(*, ansys_root: str | Path | None, product_version: str = "24.2.0",
                             service_pack: int = 0, build_id: str | None = None,
                             pyfluent_version: str, platform_id: str | None = None) -> str:
    if type(service_pack) is not int or service_pack < 0:
        raise ValueError("unsupported_fluent_version")
    return canonical_digest(dict(
        platform=platform_id or f"{platform.system()}-{platform.machine()}",
        ansys_root_sha256=root_digest(ansys_root), product_version=product_version,
        service_pack=service_pack, build_id=build_id or "unknown", pyfluent_version=pyfluent_version,
    ))


def detect_cross_sp_host_change(previous: dict, current: dict) -> dict:
    """Compare lock payloads for resume/qualification without assuming missing SP is SP0."""
    before, after = previous["source"]["service_pack"], current["source"]["service_pack"]
    if any(type(sp) is not int or sp < 0 for sp in (before, after)):
        raise ValueError("unsupported_fluent_version")
    return dict(cross_sp_host_change=before != after, previous_sp=before, current_sp=after,
                requires_micro_qualification=before != after or
                previous["host_fingerprint"] != current["host_fingerprint"])


class Fluent242QuirkResolver:
    """Describe observed constraints, optionally relative to another measured SP."""

    def resolve(self, tree: ApiTreeV2, *, reference: ApiTreeV2 | None = None) -> dict:
        nodes = tree.nodes
        result = dict(host_fingerprint=tree.host_fingerprint, product_version=tree.product_version,
                      service_pack=tree.service_pack, status="measured" if nodes else "unavailable",
                      node_count=len(nodes), readonly_paths=sorted(k for k, v in nodes.items() if v.read_only),
                      constraints={k: v.model_dump(exclude_none=True) for k, v in nodes.items()
                                   if any(x is not None for x in (v.allowed_values, v.min_value, v.max_value))})
        if reference is not None:
            if not reference.nodes or not nodes:
                raise ValueError("api_tree_required_for_comparison")
            old = reference.nodes
            result.update(reference_host=reference.host_fingerprint,
                          cross_sp_host_change=tree.service_pack != reference.service_pack,
                          added_paths=sorted(nodes.keys() - old.keys()),
                          removed_paths=sorted(old.keys() - nodes.keys()),
                          changed_paths=sorted(k for k in old.keys() & nodes.keys() if old[k] != nodes[k]))
        return result
