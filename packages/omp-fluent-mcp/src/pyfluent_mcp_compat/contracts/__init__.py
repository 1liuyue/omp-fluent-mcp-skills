"""AST-based code contract validation for run_code snippets."""
from __future__ import annotations

import ast
from typing import Any

from ._rules import (
    CONTRACT_RULE_CATALOG,
    _UNAVAILABLE_ANSYS_IMPORTS,
    _WORKFLOW_METHODS,
    _attribute_name,
    _calls_attr,
    _calls_with_arguments,
    _workflow_matches,
    contract_rule_catalog,
)
from ._visitor import _ContractVisitor


def contract_violations(code: str) -> list[tuple[str, str]]:
    """Return ``(error_code, message)`` for snippets that must not run."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    visitor = _ContractVisitor()
    visitor.visit(tree)
    found: list[tuple[str, str]] = []
    if visitor.argument_cache:
        found.append(
            (
                "workflow_argument_cache",
                "public arguments.set_state writes the snake_case cache; "
                "Execute reads task._task.Arguments. Read that object back before Execute.",
            )
        )
    if visitor.flux_keyword:
        found.append(
            (
                "flux_argument",
                "mass_flow takes zones=, not surface_names or boundaries.",
            )
        )
    if visitor.flux_physics_keyword or visitor.flux_opaque_kwargs:
        msg = (
            "results.report.fluxes.* must not pass physics= (even physics=[]); "
            "on local v242 SP0 build 10192, passing the inactive physics argument "
            "raises 'eval: unbound variable pm/boundaries' (D1). Omit physics= or "
            "use compute_boundary_flux."
        )
        if visitor.flux_opaque_kwargs and not visitor.flux_physics_keyword:
            msg += (
                " Dynamic or non-literal **kwargs unpacking on flux commands is rejected "
                "because omission of physics= cannot be verified statically."
            )
        found.append(("flux_physics_argument", msg))
    if visitor.add_child_to_task:
        found.append(
            (
                "workflow_add_child_noop",
                "AddChildToTask() does not insert a child in local watertight workflows; "
                "use InsertCompoundChildTask() and read the child list back.",
            )
        )
    if visitor.lowercase_file_name:
        found.append(
            (
                "meshing_filename_casing",
                "task._task.Arguments received 'file_name'; "
                "local geometry import Execute reads 'FileName'. The call was not executed.",
            )
        )
    if visitor.boi_size_relative_length_no:
        found.append(
            (
                "boi_size_relative_length_no",
                "Create Local Refinement Regions on v242 rejects SizeRelativeLength='no'/False "
                "with missing 'Labels'; set CreationMethod='Box' and "
                "BoundingBoxObject.SizeRelativeLength='Directly specify coordinates', "
                "then create each child via AddChildAndUpdate().",
            )
        )
    for prefix in visitor.unavailable_imports:
        found.append(("unavailable_ansys_import", _UNAVAILABLE_ANSYS_IMPORTS[prefix]))
    return found


def contract_warnings(code: str) -> list[str]:
    """Return non-blocking advisory warnings for known local PyFluent pitfalls."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    visitor = _ContractVisitor()
    visitor.visit(tree)
    warnings: list[str] = []
    if visitor.surface_integral_assigned:
        warnings.append(
            "d2_surface_integral_none_return: results.report.surface_integrals.* prints values "
            "and returns None; prefer compute_surface_integral or capture stdout / write_to_file=True."
        )
    if visitor.direct_flux_mass_flow:
        warnings.append(
            "d1_flux_report_known_defect: direct fluxes.mass_flow prints to stdout "
            "and returns None (and passing physics= raises 'eval: unbound variable "
            "pm/boundaries' on v242 build 10192); omit physics= and inactive domain=, "
            "or prefer compute_boundary_flux."
        )
    if visitor.buffer_layers_written and not visitor.calls_is_active:
        warnings.append(
            "meshing_buffer_layers_unprobed: VolumeFillControls.BufferLayers is active on v242 "
            "only when VolumeMeshPreferences/UseSizeField == 'no' (often inactive when BOIs are "
            "present); probe BufferLayers.is_active() before writing it."
        )
    if visitor.modify_mesh_refinement_ref:
        warnings.append(
            "meshing_modify_refinement_trap: 'modify_mesh_refinement' under Update Regions is "
            "not the volumetric BOI task; insert 'create_local_refinement_regions' under Add Local "
            "Sizing before Generate the Surface Mesh and add each box via AddChildAndUpdate()."
        )
    # Additional advisory warnings distilled from PyFluent 29 official examples
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "export_design_table":
                for kw in node.keywords:
                    if kw.arg == "filepath" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        val = kw.value.value
                        if not (val.startswith("/") or val.startswith("\\") or (len(val) >= 2 and val[1] == ":")):
                            warnings.append(
                                "parametric_relative_export_path: export_design_table(filepath=...) should use "
                                "an absolute path because parametric study updates change Fluent's working directory."
                            )
            elif node.func.attr == "InitializeWorkflow":
                warnings.append(
                    "workflow_initialize_reentry: calling workflow.InitializeWorkflow(...) on an already-open "
                    "workflow resets configured task arguments; check meshing_status first."
                )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "eval":
            if "scheme.exec" in code:
                warnings.append(
                    "scheme_eval_unsafe: avoid parsing scheme.exec(...) strings with eval(); prefer "
                    "compute_boundary_flux, compute_surface_integral, or report_definitions."
                )
    if "tliquidus" in code:
        warnings.append(
            "solidification_tliquidus_typo: Fluent's solidification material property is spelled "
            "'tliqidus' (without the second 'u'); probe the settings path before assigning."
        )
    return warnings


def contract_error(code: str) -> Any | None:
    violations = contract_violations(code)
    if not violations:
        return None
    from ..error_receipt import recovery_directive
    from ..error_receipt_typed import run_code_error_result

    return run_code_error_result(
        error_code=violations[0][0] if len(violations) == 1 else "contract_violation",
        message=" ".join(message for _, message in violations),
        error_class="validation",
        recovery=recovery_directive(
            "fix_arguments",
            hint="fix the generated code to satisfy the contract rule and re-validate",
        ),
    )

__all__ = [
    "CONTRACT_RULE_CATALOG",
    "contract_error",
    "contract_rule_catalog",
    "contract_violations",
    "contract_warnings",
]
