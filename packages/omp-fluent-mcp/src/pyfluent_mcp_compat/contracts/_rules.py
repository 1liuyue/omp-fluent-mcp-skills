"""Constants, rule catalog, and pure AST helpers for code contract checks."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Any


@dataclass
class _DictCell:
    keys: set[str] = field(default_factory=set)
    opaque: bool = False


def _public_arguments_receiver(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        node = node.func
    return isinstance(node, ast.Attribute) and node.attr == "arguments"


def _attribute_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _calls_attr(tree: ast.AST, name: str) -> bool:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == name
        ):
            return True
    return False


def _calls_with_arguments(tree: ast.AST, name: str) -> bool:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == name
            and (node.args or node.keywords)
        ):
            return True
    return False


_WORKFLOW_METHODS = {
    "watertight": "watertight",
    "_watertight_workflow": "watertight",
    "fault_tolerant": "faulttolerant",
    "_fault_tolerant_workflow": "faulttolerant",
    "two_dimensional_meshing": "twodimensional",
    "_two_dimensional_meshing_workflow": "twodimensional",
    "topology_based": "topology",
    "_topology_based_meshing_workflow": "topology",
    "load_workflow": "loadedworkflow",
    "create_workflow": "createdworkflow",
}


def _type_token(value: Any) -> str:
    return "".join(ch for ch in type(value).__name__.lower() if ch.isalnum())


def _workflow_matches(existing: Any, method_name: str) -> bool:
    family = _WORKFLOW_METHODS.get(method_name)
    return family is not None and family in _type_token(existing)


_FLUX_REPORT_COMMANDS = frozenset(
    {
        "mass_flow",
        "heat_transfer",
        "heat_transfer_sensible",
        "radiation_heat_transfer",
        "film_mass_flow",
        "film_heat_transfer",
        "electric_current",
        "pressure_work",
        "viscous_work",
    }
)

_ITER_WRAPPERS = frozenset(
    {
        "list",
        "tuple",
        "set",
        "frozenset",
        "reversed",
        "iter",
        "sorted",
        "enumerate",
        "zip",
        "map",
        "filter",
        "chain",
        "islice",
    }
)

_CONTAINER_MUTATORS = frozenset({"append", "insert", "extend", "add", "setdefault", "update"})
_TRUTHY_NAMES = frozenset(
    {
        "len",
        "min",
        "max",
        "sum",
        "any",
        "all",
        "abs",
        "round",
        "list",
        "tuple",
        "dict",
        "set",
        "frozenset",
        "sorted",
        "reversed",
        "enumerate",
        "zip",
        "map",
        "filter",
        "range",
        "print",
        "type",
        "getattr",
        "setattr",
        "isinstance",
        "issubclass",
        "hasattr",
        "bool",
        "int",
        "float",
        "str",
    }
)


_UNAVAILABLE_ANSYS_IMPORTS = {
    "ansys.dpf": (
        "ansys.dpf is not available in the MCP .venv; "
        "run DPF offline post-processing with .venv-dpf instead."
    ),
    "ansys.workbench": (
        "ansys.workbench is not available in the MCP .venv; "
        "run Workbench scripts with .venv-workbench instead."
    ),
    "ansys.fluent.visualization": (
        "ansys.fluent.visualization is not installed in .venv "
        "(incompatible with pyfluent-core 0.43); use render_case_figure or scripts/viz_live_probe.py."
    ),
}


def _match_unavailable_ansys_import(module_name: str | None) -> str | None:
    if not module_name:
        return None
    for prefix in _UNAVAILABLE_ANSYS_IMPORTS:
        if module_name == prefix or module_name.startswith(f"{prefix}."):
            return prefix
    return None



CONTRACT_RULE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "rule_id": "workflow_argument_cache",
        "kind": "violation",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": False,
        "keywords": ("arguments.set_state", "snake_case cache", "task._task.arguments"),
        "summary": "Block public arguments.set_state cache writes that Execute ignores.",
    },
    {
        "rule_id": "flux_argument",
        "kind": "violation",
        "scope": "hard_boundary",
        "removable_if_upstream_fixed": False,
        "keywords": ("surface_names", "boundaries=", "mass_flow takes zones"),
        "summary": "Block legacy mass_flow(surface_names=...) / boundaries= kwargs.",
    },
    {
        "rule_id": "flux_physics_argument",
        "kind": "violation",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": True,
        "keywords": ("pm/boundaries", "physics=", "results.report.fluxes"),
        "summary": "Block inactive physics= argument on results.report.fluxes.* (D1 trigger).",
    },
    {
        "rule_id": "workflow_add_child_noop",
        "kind": "violation",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": True,
        "keywords": ("addchildtotask", "insertcompoundchildtask"),
        "summary": "Block no-op AddChildToTask() in local watertight workflows.",
    },
    {
        "rule_id": "unavailable_ansys_import",
        "kind": "violation",
        "scope": "hard_boundary",
        "removable_if_upstream_fixed": False,
        "keywords": ("ansys.dpf", "ansys.workbench", "ansys.fluent.visualization"),
        "summary": "Block companion Ansys imports absent from MCP .venv with explicit routing hints.",
    },
    {
        "rule_id": "meshing_filename_casing",
        "kind": "violation",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": True,
        "keywords": ("file_name", "filename", "import geometry"),
        "summary": "Block task._task.Arguments lowercase file_name; Execute reads FileName.",
    },
    {
        "rule_id": "boi_size_relative_length_no",
        "kind": "violation",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": True,
        "keywords": ("SizeRelativeLength", "Directly specify coordinates", "Create Local Refinement Regions"),
        "summary": "Block SizeRelativeLength='no'/False on BOI bounding boxes which fails on missing Labels.",
    },
    {
        "rule_id": "meshing_buffer_layers_unprobed",
        "kind": "warning",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": True,
        "keywords": ("BufferLayers", "is_active", "UseSizeField"),
        "summary": "Warn when writing VolumeFillControls.BufferLayers without checking is_active().",
    },
    {
        "rule_id": "meshing_modify_refinement_trap",
        "kind": "warning",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": True,
        "keywords": ("modify_mesh_refinement", "create_local_refinement_regions", "AddChildAndUpdate"),
        "summary": "Warn on modify_mesh_refinement task confusion vs create_local_refinement_regions.",
    },
    {
        "rule_id": "d2_surface_integral_none_return",
        "kind": "warning",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": True,
        "keywords": ("surface_integrals", "returns none", "compute_surface_integral"),
        "summary": "Warn that surface_integrals.* prints to stdout and returns None.",
    },
    {
        "rule_id": "d1_flux_report_known_defect",
        "kind": "warning",
        "scope": "local_v242_sp0",
        "removable_if_upstream_fixed": True,
        "keywords": ("fluxes.mass_flow", "compute_boundary_flux", "domain="),
        "summary": "Warn on direct fluxes.mass_flow stdout return and inactive domain= pitfall.",
    },
)


def contract_rule_catalog() -> list[dict[str, Any]]:
    """Return a JSON-serializable catalog of static contract rules and patch scopes."""
    return [{**item, "keywords": list(item["keywords"])} for item in CONTRACT_RULE_CATALOG]
