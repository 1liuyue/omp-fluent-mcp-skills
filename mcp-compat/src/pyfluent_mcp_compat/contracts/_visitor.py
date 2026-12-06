"""AST NodeVisitor orchestrating static run_code contract checks."""
from __future__ import annotations

import ast
from typing import Any

from ._assignments import _AssignmentMixin
from ._depth_analysis import _DepthAnalysisMixin
from ._flux_analysis import _FluxAnalysisMixin
from ._rules import (
    _attribute_name,
    _public_arguments_receiver,
)
from ._scope import _ScopeMixin


class _ContractVisitor(_FluxAnalysisMixin, _DepthAnalysisMixin, _ScopeMixin, _AssignmentMixin, ast.NodeVisitor):
    def __init__(self) -> None:
        self.argument_names: set[str] = set()
        self.flux_names: set[str] = set()
        self.fluxes_names: set[str] = set()
        self.flux_containers: set[str] = set()
        self.fluxes_containers: set[str] = set()
        self.getattr_names: set[str] = {"getattr"}
        self.setattr_names: set[str] = {"setattr"}
        self.partial_names: set[str] = {"partial"}
        self.map_names: set[str] = {"map"}
        self.starmap_names: set[str] = {"starmap"}
        self.func_defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda] = {}
        self.func_returns: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda]] = {}
        self.flux_returning_funcs: set[str] = set()
        self.obj_flux_call_attrs: dict[str, set[str]] = {}
        self.class_subscript_flux: set[str] = set()
        self.class_call_flux: set[str] = set()
        self.class_iter_flux: set[str] = set()
        self.defaultdict_names: set[str] = set()
        self.func_call_depth: dict[str, int] = {}
        self.container_elem_depth: dict[str, int] = {}
        self.defaultdict_depth: dict[str, int] = {}
        self.nt_field_depth: dict[str, dict[str, int]] = {}
        self.yield_value_depth: dict[str, int] = {}
        self.return_elem_depth: dict[str, int] = {}
        self.class_attr_depth: dict[str, dict[str, int]] = {}
        self.class_subscript_depth: dict[str, int] = {}
        self.class_call_result_depth: dict[str, int] = {}
        self.class_iter_elem_depth: dict[str, int] = {}
        self.obj_attr_depth: dict[str, dict[str, int]] = {}
        self.obj_attr_assigned: dict[str, set[str]] = {}
        self._flux_depth_stack: set[int] = set()
        self._current_return_depth: int | None = None
        self._current_return_elem_depth: int | None = None
        self._current_yield_depth: int | None = None
        self._current_class_name: str | None = None
        self._arm_class_method = False
        self.namedtuple_names: set[str] = set()
        self.namedtuple_fields: dict[str, list[str]] = {}
        self._flux_return_stack: set[int] = set()
        self.flux_container_returning_funcs: set[str] = set()
        self.fluxes_returning_funcs: set[str] = set()
        self.fluxes_container_returning_funcs: set[str] = set()
        self.callable_containers: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda]] = {}
        self.bound_partials: dict[
            str,
            tuple[list[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda], list[ast.AST], list[ast.keyword]],
        ] = {}
        self.pending_starmaps: dict[str, tuple[ast.AST, ast.AST]] = {}
        self.bound_container_mutators: dict[str, str] = {}
        self.class_flux_attrs: dict[str, set[str]] = {}
        self.class_fluxes_attrs: dict[str, set[str]] = {}
        self.obj_flux_attrs: dict[str, set[str]] = {}
        self.obj_fluxes_attrs: dict[str, set[str]] = {}
        self.func_attr_mutations: dict[str, list[tuple[int, str, str, str]]] = {}
        self.func_container_mutations: dict[str, list[tuple[int, str, str, int | None, str | None]]] = {}
        self.instance_classes: dict[str, str] = {}
        self._active_func_calls: set[str] = set()
        self._active_callable_ids: set[int] = set()
        self._current_func_returns: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda] | None = None
        self.dynamic_class_aliases: set[str] = set()
        self._current_func_flux_ret: list[bool] | None = None
        self._current_func_params: list[str] | None = None
        self._current_func_attr_mutations: list[tuple[int, str, str, str]] | None = None
        self._current_func_container_mutations: list[tuple[int, str, str, int | None, str | None]] | None = None
        self._current_class_self: tuple[str, str] | None = None
        self._direct_dict_call_funcs: set[int] = set()
        self.dict_cells: dict[str, _DictCell] = {}
        self.dict_literals: dict[str, ast.AST] = {}
        self.str_consts: dict[str, str] = {}
        self.argument_cache = False
        self.flux_keyword = False
        self.flux_physics_keyword = False
        self.flux_opaque_kwargs = False
        self.add_child_to_task = False
        self.lowercase_file_name = False
        self.boi_size_relative_length_no = False
        self.buffer_layers_written = False
        self.calls_is_active = False
        self.modify_mesh_refinement_ref = False
        self.surface_integral_assigned = False
        self.direct_flux_mass_flow = False
        self.unavailable_imports: list[str] = []

    @staticmethod
    def _is_surface_integral_call(node: ast.AST) -> bool:
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            return False
        return _attribute_name(node.func.value) == "surface_integrals"

    @staticmethod
    def _has_file_name_dict_key(node: ast.AST) -> bool:
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and key.value == "file_name":
                    return True
        return False

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and node.value.strip().lower() == "modify_mesh_refinement":
            self.modify_mesh_refinement_ref = True

    def _inspect_arguments_payload(self, expr: ast.AST, seen: set[int] | None = None) -> None:
        if seen is None:
            seen = set()
        if id(expr) in seen:
            return
        seen.add(id(expr))
        if isinstance(expr, ast.Name):
            target = self.dict_literals.get(expr.id)
            if target is not None:
                self._inspect_arguments_payload(target, seen)
            return
        if isinstance(expr, ast.Dict):
            for k_node, v_node in zip(expr.keys, expr.values):
                if k_node is None:
                    self._inspect_arguments_payload(v_node, seen)
                    continue
                key = self._resolve_str(k_node)
                if key == "SizeRelativeLength":
                    if isinstance(v_node, ast.Constant) and v_node.value is False:
                        self.boi_size_relative_length_no = True
                    else:
                        v_str = self._resolve_str(v_node)
                        if v_str is not None and v_str.strip().lower() in {"no", "false"}:
                            self.boi_size_relative_length_no = True
                elif key == "BufferLayers":
                    self.buffer_layers_written = True
                self._inspect_arguments_payload(v_node, seen)
            return
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Name) and expr.func.id == "dict":
                for kw in expr.keywords:
                    if kw.arg == "SizeRelativeLength":
                        if isinstance(kw.value, ast.Constant) and kw.value.value is False:
                            self.boi_size_relative_length_no = True
                        else:
                            v_str = self._resolve_str(kw.value)
                            if v_str is not None and v_str.strip().lower() in {"no", "false"}:
                                self.boi_size_relative_length_no = True
                    elif kw.arg == "BufferLayers":
                        self.buffer_layers_written = True
                    self._inspect_arguments_payload(kw.value, seen)
            for arg in expr.args:
                self._inspect_arguments_payload(arg, seen)
            return
        for child in ast.iter_child_nodes(expr):
            self._inspect_arguments_payload(child, seen)

    def _invoke_callables(self, cbs: list[Any], call_node: ast.Call) -> None:
        for cb in cbs:
            cid = id(cb)
            if cid in self._active_callable_ids:
                continue
            body_nodes = [cb.body] if isinstance(cb, ast.Lambda) else list(cb.body)
            self._active_callable_ids.add(cid)
            try:
                self._bind_call_params_and_visit(cb.args, call_node, body_nodes)
            finally:
                self._active_callable_ids.discard(cid)

    def _visit_partial_dispatch(self, func: ast.AST, node: ast.Call) -> None:
        cbs: list[Any] = []
        b_args: list[ast.AST] = []
        b_kws: list[ast.keyword] = []
        if self._is_partial_call(func) and func.args:
            cbs = self._resolve_callables(func.args[0])
            b_args, b_kws = list(func.args[1:]), list(func.keywords)
        elif isinstance(func, ast.Name) and func.id in self.bound_partials:
            cbs, b_args, b_kws = self.bound_partials[func.id]
        if not cbs:
            return
        combined_args = [*b_args, *node.args]
        combined_kws = [*b_kws, *node.keywords]
        if any(
            self._contains_flux_expr(a) or self._contains_fluxes_container(a)
            for a in [*combined_args, *(kw.value for kw in combined_kws)]
        ):
            synth = ast.Call(func=func, args=combined_args, keywords=combined_kws)
            self._invoke_callables(cbs, synth)

    def _visit_map_call(self, node: ast.Call) -> None:
        cb, *iters = node.args
        if not any(self._contains_flux_expr(it) or self._contains_fluxes_container(it) for it in iters):
            return
        for resolved_cb in self._resolve_callables(cb):
            body_nodes = [resolved_cb.body] if isinstance(resolved_cb, ast.Lambda) else list(resolved_cb.body)
            pos_params = [*resolved_cb.args.posonlyargs, *resolved_cb.args.args]
            saved = self._snapshot_scopes()
            self._clear_names_in_scope(self._param_names(resolved_cb.args))
            for idx, it in enumerate(iters):
                if idx < len(pos_params):
                    pname = pos_params[idx].arg
                    if self._contains_flux_expr(it):
                        self.flux_names.add(pname)
                    if self._contains_fluxes_container(it):
                        self.fluxes_names.add(pname)
                elif resolved_cb.args.vararg is not None and self._contains_flux_expr(it):
                    self.flux_containers.add(resolved_cb.args.vararg.arg)
            try:
                for stmt in body_nodes:
                    self.visit(stmt)
            finally:
                self._restore_scopes(saved)

    def _visit_tracked_mutations(self, func: ast.Name, node: ast.Call) -> None:
        def _arg_at(idx: int, name: str) -> ast.AST | None:
            return node.args[idx] if idx < len(node.args) else next(
                (kw.value for kw in node.keywords if kw.arg == name), None
            )

        if func.id in self.setattr_names and len(node.args) >= 3 and isinstance(node.args[0], ast.Name):
            attr = self._resolve_str(node.args[1]) or "<dynamic>"
            self._record_obj_attr_mutation(node.args[0].id, attr, node.args[2])
        if func.id in self.func_attr_mutations:
            for p_idx, p_name, attr, kind in self.func_attr_mutations[func.id]:
                target_arg = _arg_at(p_idx, p_name)
                if isinstance(target_arg, ast.Name):
                    bucket = self.obj_flux_attrs if kind == "flux" else self.obj_fluxes_attrs
                    bucket.setdefault(target_arg.id, set()).add(attr)
        if func.id in self.func_container_mutations:
            for dst_idx, dst_name, mode, src_idx, src_name in self.func_container_mutations[func.id]:
                dst_arg = _arg_at(dst_idx, dst_name)
                if not isinstance(dst_arg, ast.Name):
                    continue
                if mode == "const_flux":
                    self.flux_containers.add(dst_arg.id)
                elif mode == "const_fluxes":
                    self.fluxes_containers.add(dst_arg.id)
                elif mode == "param" and src_idx is not None:
                    src_arg = _arg_at(src_idx, src_name)
                    if src_arg is not None:
                        self._taint_container_from_values(dst_arg.id, [src_arg])

    def _visit_attr_call(self, func: ast.Attribute, node: ast.Call) -> None:
        receiver = func.value
        if func.attr == "update" and isinstance(receiver, ast.Name):
            cell = self._get_or_create_cell(receiver.id)
            for arg in node.args:
                keys, opaque = self._extract_dict_keys(arg)
                cell.keys.update(keys)
                cell.opaque = cell.opaque or opaque
            for kw in node.keywords:
                if kw.arg is None:
                    keys, opaque = self._extract_dict_keys(kw.value)
                    cell.keys.update(keys)
                    cell.opaque = cell.opaque or opaque
                else:
                    cell.keys.add(kw.arg)
        elif func.attr == "setdefault" and isinstance(receiver, ast.Name):
            cell = self._get_or_create_cell(receiver.id)
            key = self._resolve_str(node.args[0]) if node.args else None
            if key is not None:
                cell.keys.add(key)
            else:
                cell.opaque = True
        if func.attr == "set_state" and (
            _public_arguments_receiver(receiver)
            or (isinstance(receiver, ast.Name) and receiver.id in self.argument_names)
        ):
            self.argument_cache = True
        if func.attr == "AddChildToTask":
            self.add_child_to_task = True
        if func.attr == "is_active":
            self.calls_is_active = True
        if func.attr in {"update_dict", "set_state"} and _attribute_name(receiver) == "Arguments":
            for arg in node.args:
                if self._has_file_name_dict_key(arg):
                    self.lowercase_file_name = True
                self._inspect_arguments_payload(arg)
            for kw in node.keywords:
                if kw.arg == "file_name" or self._has_file_name_dict_key(kw.value):
                    self.lowercase_file_name = True
                if kw.arg == "SizeRelativeLength":
                    v_str = self._resolve_str(kw.value)
                    if (isinstance(kw.value, ast.Constant) and kw.value.value is False) or (
                        v_str is not None and v_str.strip().lower() in {"no", "false"}
                    ):
                        self.boi_size_relative_length_no = True
                elif kw.arg == "BufferLayers":
                    self.buffer_layers_written = True
                self._inspect_arguments_payload(kw.value)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Lambda):
            for arg in node.args:
                self.visit(arg)
            for kw in node.keywords:
                self.visit(kw.value)
            self._bind_call_params_and_visit(func.args, node, [func.body])
            return
        if isinstance(func, ast.Attribute) and func.attr in {"update", "setdefault"} and isinstance(func.value, ast.Name):
            self._direct_dict_call_funcs.add(id(func))
        self.generic_visit(node)

        for arg in node.args:
            if isinstance(arg, ast.Name) and arg.id in self.dict_cells:
                self.dict_cells[arg.id].opaque = True
        for kw in node.keywords:
            if kw.arg is not None and isinstance(kw.value, ast.Name) and kw.value.id in self.dict_cells:
                self.dict_cells[kw.value.id].opaque = True

        if self._is_partial_call(node) and node.args and self._is_flux_expr(node.args[0]):
            self._flux(node)
            return

        self._visit_partial_dispatch(func, node)
        if isinstance(func, ast.Name) and func.id in self.map_names and len(node.args) >= 2:
            self._visit_map_call(node)

        call_mentions_flux = any(
            self._contains_flux_expr(a) or self._contains_fluxes_container(a)
            for a in [*node.args, *(kw.value for kw in node.keywords)]
        )
        active_fns = [
            fn_def
            for fn_def in self._resolve_callables(func)
            if call_mentions_flux
            or self._defaults_carry_flux(fn_def)
            or any(self._value_has_callable_depth(arg) for arg in self._call_arg_values(node))
        ]
        self._invoke_callables(active_fns, node)

        if isinstance(func, ast.Name):
            self._visit_tracked_mutations(func, node)
            if func.id in {"list", "tuple", "set", "frozenset", "any", "all", "sum", "deque"} and node.args:
                for arg in node.args:
                    if self._is_starmap_call(arg):
                        self._evaluate_starmap(arg.args[0], arg.args[1])
                    elif isinstance(arg, ast.Name) and arg.id in self.pending_starmaps:
                        self._evaluate_starmap(*self.pending_starmaps[arg.id])

        if self._is_flux_expr(func):
            self._flux(node)
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "mass_flow"
                and self._is_fluxes_container(func.value)
            ) or self._getattr_flux_target(func) == ("mass_flow", True):
                self.direct_flux_mass_flow = True
            return

        if mut_target := self._resolve_container_mutator_target(func):
            self._taint_container_from_values(mut_target, [*node.args, *(kw.value for kw in node.keywords)])
        if isinstance(func, ast.Attribute):
            self._visit_attr_call(func, node)

    def _flux(self, node: ast.Call) -> None:
        kw_names: set[str] = set()
        opaque = False
        for keyword in node.keywords:
            if keyword.arg is not None:
                kw_names.add(keyword.arg)
            else:
                sub_keys, sub_opaque = self._extract_dict_keys(keyword.value)
                kw_names.update(sub_keys)
                opaque = opaque or sub_opaque
        if {"surface_names", "boundaries"} & kw_names:
            self.flux_keyword = True
        if "physics" in kw_names:
            self.flux_physics_keyword = True
        if opaque:
            self.flux_opaque_kwargs = True
