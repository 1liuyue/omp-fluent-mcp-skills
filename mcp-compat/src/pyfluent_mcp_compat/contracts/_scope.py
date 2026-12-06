"""Scope snapshots, import guards, and control-flow traversal mixin."""
from __future__ import annotations

import ast
from typing import Any

from ._rules import _DictCell, _match_unavailable_ansys_import


class _ScopeMixin:
    def _record_unavailable_import(self, module_name: str | None) -> None:
        prefix = _match_unavailable_ansys_import(module_name)
        if prefix and prefix not in self.unavailable_imports:
            self.unavailable_imports.append(prefix)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._record_unavailable_import(alias.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0:
            self._record_unavailable_import(node.module)
            if node.module == "ansys":
                for alias in node.names:
                    self._record_unavailable_import(f"ansys.{alias.name}")
            elif node.module == "ansys.fluent":
                for alias in node.names:
                    self._record_unavailable_import(f"ansys.fluent.{alias.name}")
            elif node.module == "functools":
                for alias in node.names:
                    if alias.name == "partial":
                        self.partial_names.add(alias.asname or alias.name)
            elif node.module == "itertools":
                for alias in node.names:
                    if alias.name == "starmap":
                        self.starmap_names.add(alias.asname or alias.name)
            elif node.module == "collections":
                for alias in node.names:
                    if alias.name == "namedtuple":
                        self.namedtuple_names.add(alias.asname or alias.name)
                    elif alias.name == "defaultdict":
                        self.defaultdict_names.add(alias.asname or alias.name)

    def _snapshot_scopes(self):
        cloned_by_id: dict[int, _DictCell] = {}
        cloned_cells: dict[str, _DictCell] = {}
        for name, cell in self.dict_cells.items():
            cid = id(cell)
            if cid not in cloned_by_id:
                cloned_by_id[cid] = _DictCell(set(cell.keys), cell.opaque)
            cloned_cells[name] = cloned_by_id[cid]
        return (
            cloned_cells,
            dict(self.str_consts),
            set(self.flux_names),
            set(self.fluxes_names),
            set(self.flux_containers),
            set(self.fluxes_containers),
            set(self.getattr_names),
            set(self.setattr_names),
            set(self.partial_names),
            set(self.map_names),
            set(self.starmap_names),
            dict(self.func_defs),
            dict(self.func_returns),
            set(self.flux_returning_funcs),
            set(self.flux_container_returning_funcs),
            set(self.fluxes_returning_funcs),
            set(self.fluxes_container_returning_funcs),
            dict(self.callable_containers),
            dict(self.bound_partials),
            dict(self.pending_starmaps),
            dict(self.bound_container_mutators),
            {k: set(v) for k, v in self.obj_flux_attrs.items()},
            {k: set(v) for k, v in self.obj_fluxes_attrs.items()},
            dict(self.instance_classes),
            dict(self.func_call_depth),
            dict(self.container_elem_depth),
            dict(self.defaultdict_depth),
            {key: dict(value) for key, value in self.nt_field_depth.items()},
            dict(self.yield_value_depth),
            dict(self.return_elem_depth),
            {key: dict(value) for key, value in self.obj_attr_depth.items()},
            {key: set(value) for key, value in self.obj_attr_assigned.items()},
        )

    def _restore_scopes(self, saved) -> None:
        (
            self.dict_cells,
            self.str_consts,
            self.flux_names,
            self.fluxes_names,
            self.flux_containers,
            self.fluxes_containers,
            self.getattr_names,
            self.setattr_names,
            self.partial_names,
            self.map_names,
            self.starmap_names,
            self.func_defs,
            self.func_returns,
            self.flux_returning_funcs,
            self.flux_container_returning_funcs,
            self.fluxes_returning_funcs,
            self.fluxes_container_returning_funcs,
            self.callable_containers,
            self.bound_partials,
            self.pending_starmaps,
            self.bound_container_mutators,
            self.obj_flux_attrs,
            self.obj_fluxes_attrs,
            self.instance_classes,
            self.func_call_depth,
            self.container_elem_depth,
            self.defaultdict_depth,
            self.nt_field_depth,
            self.yield_value_depth,
            self.return_elem_depth,
            self.obj_attr_depth,
            self.obj_attr_assigned,
        ) = saved

    def _clear_names_in_scope(self, names: list[str]) -> None:
        for name in names:
            self.dict_cells.pop(name, None)
            self.str_consts.pop(name, None)
            self.flux_names.discard(name)
            self.fluxes_names.discard(name)
            self.flux_containers.discard(name)
            self.fluxes_containers.discard(name)
            self.getattr_names.discard(name)
            self.setattr_names.discard(name)
            self.partial_names.discard(name)
            self.map_names.discard(name)
            self.starmap_names.discard(name)
            self.func_defs.pop(name, None)
            self.func_returns.pop(name, None)
            self.flux_returning_funcs.discard(name)
            self.flux_container_returning_funcs.discard(name)
            self.fluxes_returning_funcs.discard(name)
            self.fluxes_container_returning_funcs.discard(name)
            self.callable_containers.pop(name, None)
            self.bound_partials.pop(name, None)
            self.pending_starmaps.pop(name, None)
            self.bound_container_mutators.pop(name, None)
            self.obj_flux_attrs.pop(name, None)
            self.obj_fluxes_attrs.pop(name, None)
            self.instance_classes.pop(name, None)
            self.func_call_depth.pop(name, None)
            self.container_elem_depth.pop(name, None)
            self.defaultdict_depth.pop(name, None)
            self.nt_field_depth.pop(name, None)
            self.yield_value_depth.pop(name, None)
            self.return_elem_depth.pop(name, None)
            self.obj_attr_depth.pop(name, None)
            self.obj_attr_assigned.pop(name, None)

    @staticmethod
    def _param_names(params: ast.arguments) -> list[str]:
        arg_nodes = [
            *params.posonlyargs,
            *params.args,
            *params.kwonlyargs,
            *([params.vararg] if params.vararg else []),
            *([params.kwarg] if params.kwarg else []),
        ]
        return [arg.arg for arg in arg_nodes]

    def _bind_call_params_and_visit(
        self,
        params: ast.arguments,
        call_node: ast.Call,
        body_nodes: list[ast.AST],
    ) -> None:
        saved = self._snapshot_scopes()
        pnames = self._param_names(params)
        self._clear_names_in_scope(pnames)
        positional_params = [*params.posonlyargs, *params.args]
        bound: dict[str, ast.AST] = {}
        for idx, arg in enumerate(call_node.args):
            if isinstance(arg, ast.Starred):
                continue
            if idx < len(positional_params):
                bound[positional_params[idx].arg] = arg
            elif params.vararg is not None and self._contains_flux_expr(arg):
                self.flux_containers.add(params.vararg.arg)
        named_params = {p.arg for p in [*params.args, *params.kwonlyargs]}
        for kw in call_node.keywords:
            if kw.arg is not None and kw.arg in named_params:
                bound[kw.arg] = kw.value
            elif kw.arg is None and params.kwarg is not None:
                self.dict_cells[params.kwarg.arg] = _DictCell(opaque=True)
        self._bind_missing_defaults(params, bound)
        for pname, val in bound.items():
            if self._is_flux_expr(val):
                self.flux_names.add(pname)
            elif self._is_fluxes_container(val):
                self.fluxes_names.add(pname)
            elif self._contains_flux_expr(val):
                self.flux_containers.add(pname)
            elif self._contains_fluxes_container(val):
                self.fluxes_containers.add(pname)
            self._bind_callable_depth(pname, val)
        try:
            for stmt in body_nodes:
                self.visit(stmt)
        finally:
            self._restore_scopes(saved)

    def _bind_missing_defaults(self, params: ast.arguments, bound: dict[str, ast.AST]) -> None:
        positional = [*params.posonlyargs, *params.args]
        if params.defaults:
            start = len(positional) - len(params.defaults)
            for param, default in zip(positional[start:], params.defaults):
                bound.setdefault(param.arg, default)
        for param, default in zip(params.kwonlyargs, params.kw_defaults):
            if default is not None:
                bound.setdefault(param.arg, default)

    def _defaults_carry_flux(self, fn_def: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> bool:
        defaults = [
            *fn_def.args.defaults,
            *(item for item in fn_def.args.kw_defaults if item is not None),
        ]
        return any(
            self._contains_flux_expr(item)
            or self._contains_fluxes_container(item)
            or self._value_has_callable_depth(item)
            for item in defaults
        )

    def _note_yielded(self, value: ast.AST | None) -> None:
        if value is None or self._current_func_flux_ret is None:
            return
        if self._contains_flux_expr(value):
            self._current_func_flux_ret[1] = True
        if self._contains_fluxes_container(value):
            self._current_func_flux_ret[3] = True
        self._note_yield_depth(self._calls_until_flux(value))

    def visit_Yield(self, node: ast.Yield) -> None:
        self.generic_visit(node)
        self._note_yielded(node.value)

    def visit_YieldFrom(self, node: ast.YieldFrom) -> None:
        self.generic_visit(node)
        self._note_yielded(node.value)
        self._note_yield_depth(self._element_depth(node.value))

    def visit_Return(self, node: ast.Return) -> None:
        self.generic_visit(node)
        if node.value is not None:
            if self._current_func_returns is not None:
                self._current_func_returns.extend(self._resolve_callables(node.value))
            if self._current_func_flux_ret is not None:
                if self._is_flux_expr(node.value):
                    self._current_func_flux_ret[0] = True
                if self._contains_flux_expr(node.value):
                    self._current_func_flux_ret[1] = True
                if self._is_fluxes_container(node.value):
                    self._current_func_flux_ret[2] = True
                if self._contains_fluxes_container(node.value):
                    self._current_func_flux_ret[3] = True
            self._note_return_depth(node.value)

    def _visit_scoped_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.func_defs[node.name] = node
        on_class = self._arm_class_method
        self._arm_class_method = False
        saved = self._snapshot_scopes()
        prev_returns = self._current_func_returns
        prev_flux_ret = self._current_func_flux_ret
        prev_params = self._current_func_params
        prev_muts = self._current_func_attr_mutations
        prev_cmuts = self._current_func_container_mutations
        prev_ret_depth = self._current_return_depth
        prev_ret_elem = self._current_return_elem_depth
        prev_yield_depth = self._current_yield_depth
        self._current_return_depth = None
        self._current_return_elem_depth = None
        self._current_yield_depth = None
        self._current_func_returns = []
        self._current_func_flux_ret = [False, False, False, False]
        self._current_func_params = [a.arg for a in [*node.args.posonlyargs, *node.args.args]]
        self._current_func_attr_mutations = []
        self._current_func_container_mutations = []
        self._clear_names_in_scope(self._param_names(node.args))
        collected: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda] = []
        flux_ret = [False, False, False, False]
        muts: list[tuple[int, str, str, str]] = []
        cmuts: list[tuple[int, str, str, int | None, str | None]] = []
        nested_flux_returning: set[str] = set()
        nested_flux_containers: set[str] = set()
        nested_fluxes_returning: set[str] = set()
        nested_fluxes_containers: set[str] = set()
        ret_depth: int | None = None
        ret_elem: int | None = None
        yield_depth: int | None = None
        try:
            self.generic_visit(node)
            collected = list(self._current_func_returns)
            flux_ret = list(self._current_func_flux_ret)
            muts = list(self._current_func_attr_mutations)
            cmuts = list(self._current_func_container_mutations)
            nested_flux_returning = set(self.flux_returning_funcs)
            nested_flux_containers = set(self.flux_container_returning_funcs)
            nested_fluxes_returning = set(self.fluxes_returning_funcs)
            nested_fluxes_containers = set(self.fluxes_container_returning_funcs)
            ret_depth = self._current_return_depth
            ret_elem = self._current_return_elem_depth
            yield_depth = self._current_yield_depth
        finally:
            self._current_func_returns = prev_returns
            self._current_func_flux_ret = prev_flux_ret
            self._current_func_params = prev_params
            self._current_func_attr_mutations = prev_muts
            self._current_func_container_mutations = prev_cmuts
            self._current_return_depth = prev_ret_depth
            self._current_return_elem_depth = prev_ret_elem
            self._current_yield_depth = prev_yield_depth
            self._restore_scopes(saved)
        self.flux_returning_funcs.update(nested_flux_returning)
        self.flux_container_returning_funcs.update(nested_flux_containers)
        self.fluxes_returning_funcs.update(nested_fluxes_returning)
        self.fluxes_container_returning_funcs.update(nested_fluxes_containers)
        if collected:
            self.func_returns[node.name] = collected
        if flux_ret[0]:
            self.flux_returning_funcs.add(node.name)
        if flux_ret[1]:
            self.flux_container_returning_funcs.add(node.name)
        if flux_ret[2]:
            self.fluxes_returning_funcs.add(node.name)
        if flux_ret[3]:
            self.fluxes_container_returning_funcs.add(node.name)
        if muts:
            self.func_attr_mutations[node.name] = muts
        if cmuts:
            self.func_container_mutations[node.name] = cmuts
        if self._current_class_self is not None:
            cls_name = self._current_class_self[0]
            if node.name == "__getitem__" and flux_ret[0]:
                self.class_subscript_flux.add(cls_name)
            elif node.name == "__call__" and flux_ret[0]:
                self.class_call_flux.add(cls_name)
            elif node.name == "__iter__" and (flux_ret[0] or flux_ret[1]):
                self.class_iter_flux.add(cls_name)
        self._store_func_depth(node.name, ret_depth, ret_elem, yield_depth, on_class=on_class)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_scoped_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_scoped_func(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for base in node.bases:
            self.visit(base)
        for kw in node.keywords:
            self.visit(kw.value)
        body_targets: set[str] = set()
        for stmt in node.body:
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        body_targets.add(tgt.id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                body_targets.add(stmt.target.id)
        self.class_flux_attrs.setdefault(node.name, set())
        self.class_fluxes_attrs.setdefault(node.name, set())
        saved = self._snapshot_scopes()
        prev_cls_self = self._current_class_self
        prev_cls_name = self._current_class_name
        self._current_class_name = node.name
        try:
            for stmt in node.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    pos = [*stmt.args.posonlyargs, *stmt.args.args]
                    self._current_class_self = (node.name, pos[0].arg) if pos else None
                    self._arm_class_method = True
                    self.visit(stmt)
                else:
                    self._current_class_self = None
                    self.visit(stmt)
            self.class_flux_attrs[node.name].update(body_targets & self.flux_names)
            self.class_fluxes_attrs[node.name].update(body_targets & self.fluxes_names)
        finally:
            self._current_class_self = prev_cls_self
            self._current_class_name = prev_cls_name
            self._restore_scopes(saved)

    def _evaluate_starmap(self, cb_node: ast.AST, iter_node: ast.AST) -> None:
        if not (self._contains_flux_expr(iter_node) or self._contains_fluxes_container(iter_node)):
            return
        for cb in self._resolve_callables(cb_node):
            cid = id(cb)
            if cid in self._active_callable_ids:
                continue
            body_nodes = [cb.body] if isinstance(cb, ast.Lambda) else list(cb.body)
            pos_params = [*cb.args.posonlyargs, *cb.args.args]
            rows = list(iter_node.elts) if isinstance(iter_node, (ast.Tuple, ast.List, ast.Set)) else []
            self._active_callable_ids.add(cid)
            try:
                if rows and all(isinstance(r, (ast.Tuple, ast.List)) for r in rows):
                    for row in rows:
                        if any(self._contains_flux_expr(elt) or self._contains_fluxes_container(elt) for elt in row.elts):
                            synth = ast.Call(func=cb_node, args=list(row.elts), keywords=[])
                            self._bind_call_params_and_visit(cb.args, synth, body_nodes)
                else:
                    saved = self._snapshot_scopes()
                    self._clear_names_in_scope(self._param_names(cb.args))
                    if self._contains_flux_expr(iter_node):
                        for p in pos_params:
                            self.flux_names.add(p.arg)
                        if cb.args.vararg is not None:
                            self.flux_containers.add(cb.args.vararg.arg)
                    if self._contains_fluxes_container(iter_node):
                        for p in pos_params:
                            self.fluxes_names.add(p.arg)
                        if cb.args.vararg is not None:
                            self.fluxes_containers.add(cb.args.vararg.arg)
                    try:
                        for stmt in body_nodes:
                            self.visit(stmt)
                    finally:
                        self._restore_scopes(saved)
            finally:
                self._active_callable_ids.discard(cid)

    def _visit_comprehension(self, generators: list[ast.comprehension], exprs: list[ast.AST]) -> None:
        saved = self._snapshot_scopes()
        try:
            for comp in generators:
                self.visit(comp.iter)
                if self._is_starmap_call(comp.iter):
                    self._evaluate_starmap(comp.iter.args[0], comp.iter.args[1])
                elif isinstance(comp.iter, ast.Name) and comp.iter.id in self.pending_starmaps:
                    self._evaluate_starmap(*self.pending_starmaps[comp.iter.id])
                target_names = [n.id for n in ast.walk(comp.target) if isinstance(n, ast.Name)]
                self._clear_names_in_scope(target_names)
                if self._contains_flux_expr(comp.iter):
                    self.flux_names.update(target_names)
                if self._contains_fluxes_container(comp.iter):
                    self.fluxes_names.update(target_names)
                self._bind_iter_names(target_names, comp.iter)
                for cond in comp.ifs:
                    self.visit(cond)
            for expr in exprs:
                self.visit(expr)
        finally:
            self._restore_scopes(saved)

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, [node.elt])

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, [node.elt])

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, [node.elt])

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, [node.key, node.value])

    def _visit_loop(self, target: ast.AST, iter_node: ast.AST, body: list[ast.stmt], orelse: list[ast.stmt]) -> None:
        self.visit(iter_node)
        if self._is_starmap_call(iter_node):
            self._evaluate_starmap(iter_node.args[0], iter_node.args[1])
        elif isinstance(iter_node, ast.Name) and iter_node.id in self.pending_starmaps:
            self._evaluate_starmap(*self.pending_starmaps[iter_node.id])
        target_names = [node.id for node in ast.walk(target) if isinstance(node, ast.Name)]
        if target_names:
            saved = self._snapshot_scopes()
            if self._contains_flux_expr(iter_node):
                self.flux_names.update(target_names)
            if self._contains_fluxes_container(iter_node):
                self.fluxes_names.update(target_names)
            self._bind_iter_names(target_names, iter_node)
            try:
                for stmt in body:
                    self.visit(stmt)
                for stmt in orelse:
                    self.visit(stmt)
            finally:
                self._restore_scopes(saved)
        else:
            for stmt in body:
                self.visit(stmt)
            for stmt in orelse:
                self.visit(stmt)

    def visit_For(self, node: ast.For) -> None:
        self._visit_loop(node.target, node.iter, node.body, node.orelse)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_loop(node.target, node.iter, node.body, node.orelse)
