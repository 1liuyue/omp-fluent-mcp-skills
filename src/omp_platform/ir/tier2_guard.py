"""Offline Tier 2 policy. Runtime API-tree qualification remains mandatory."""
import re
from collections.abc import Set, Iterator

from .physics_modules import PHYSICS_REGISTRY

_CORE = frozenset({
    "setup.materials", "setup.boundary_conditions", "setup.cell_zone_conditions",
    "setup.mesh_interfaces", "setup.named_expressions", "setup.reference_values",
    "setup.periodic_conditions", "setup.dynamic_mesh", "solution.initialization",
    "solution.monitor", "solution.report_definitions", "solution.calculation_activity",
    "solution.methods.p_v_coupling.flow_scheme", "solution.methods.discretization_scheme",
    "solution.methods.pseudo_time_method.formulation.coupled_solver",
})
_BLOCKED = ("file", "parallel", "solution.run_calculation", "results.graphics.picture")
_SENSITIVE = re.compile("tui|scheme|command|file_name|directory|udf")


class _OwnedPaths(Set[str]):
    """Live view so a newly registered module is protected immediately."""

    def __contains__(self, item):
        return item in _CORE or item in PHYSICS_REGISTRY.owned_paths

    def __iter__(self) -> Iterator[str]:
        return iter(_CORE | PHYSICS_REGISTRY.owned_paths)

    def __len__(self) -> int:
        return len(_CORE | PHYSICS_REGISTRY.owned_paths)


TIER1_OWNED_PATH_REGISTRY = _OwnedPaths()


def _overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def guard_tier2_path(path: str) -> None:
    # Reject aliases, indexing, parent writes and noncanonical traversal syntax.
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z][a-zA-Z0-9_]*)*", path):
        raise ValueError(f"forbidden_tier2_path: {path}")
    path = path.lower().removeprefix("settings.")
    if _SENSITIVE.search(path) or any(_overlap(path, root) for root in _BLOCKED):
        raise ValueError(f"forbidden_tier2_path: {path}")
    if any(_overlap(path, root) for root in TIER1_OWNED_PATH_REGISTRY):
        raise ValueError(f"shadowed_by_tier1_primitive: {path}")
