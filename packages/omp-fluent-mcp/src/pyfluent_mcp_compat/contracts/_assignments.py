"""Assignment, dict-cell, and container mutation tracking mixin."""
from __future__ import annotations

import ast
from typing import Any

from ._rules import _CONTAINER_MUTATORS, _DictCell, _public_arguments_receiver


class _AssignmentMixin:
    def _get_or_create_cell(self, name: str) -> _DictCell:
        cell = self.dict_cells.get(name)
        if cell is None:
            cell = _DictCell(opaque=True)
            self.dict_cells[name] = cell
        return cell

    def _resolve_str(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return self.str_consts.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self._resolve_str(node.left)
            right = self._resolve_str(node.right)
            if left is not None and right is not None:
                return left + right
            return None
        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    parts.append(part.value)
                elif isinstance(part, ast.FormattedValue) and part.format_spec is None and part.conversion == -1:
                    resolved = self._resolve_str(part.value)
                    if resolved is None:
                        return None
                    parts.append(resolved)
                else:
                    return None
            return "".join(parts)
        return None

    def _extract_dict_keys(self, node: ast.AST) -> tuple[set[str], bool]:
        keys: set[str] = set()
        opaque = False
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if k is None:
                    sub_keys, sub_opaque = self._extract_dict_keys(v)
                    keys.update(sub_keys)
                    opaque = opaque or sub_opaque
                else:
                    resolved = self._resolve_str(k)
                    if resolved is not None:
                        keys.add(resolved)
                    else:
                        opaque = True
            return keys, opaque
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
            for arg in node.args:
                sub_keys, sub_opaque = self._extract_dict_keys(arg)
                keys.update(sub_keys)
                opaque = opaque or sub_opaque
            for kw in node.keywords:
                if kw.arg is None:
                    sub_keys, sub_opaque = self._extract_dict_keys(kw.value)
                    keys.update(sub_keys)
                    opaque = opaque or sub_opaque
                else:
                    keys.add(kw.arg)
            return keys, opaque
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            lk, lo = self._extract_dict_keys(node.left)
            rk, ro = self._extract_dict_keys(node.right)
            return lk | rk, lo or ro
        if isinstance(node, ast.Name):
            cell = self.dict_cells.get(node.id)
            if cell is not None:
                return set(cell.keys), cell.opaque
            return set(), True
        return set(), True

    def _type_constructor(self, node: ast.AST) -> ast.Call | None:
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "type"
            and len(node.args) >= 3
            and isinstance(node.args[2], ast.Dict)
        ):
            return node
        return None

    def _type_class(self, node: ast.AST) -> str | None:
        ctor = self._type_constructor(node)
        if ctor is None and isinstance(node, ast.Call):
            ctor = self._type_constructor(node.func)
        if ctor is None:
            return None
        key = f"__type_{id(ctor)}"
        if key not in self.class_flux_attrs:
            self.class_flux_attrs[key] = set()
            self.class_fluxes_attrs[key] = set()
            namespace = ctor.args[2]
            assert isinstance(namespace, ast.Dict)
            for dict_key, val in zip(namespace.keys, namespace.values):
                if dict_key is None:
                    continue
                attr = self._resolve_str(dict_key)
                if attr is None:
                    continue
                if self._is_flux_expr(val):
                    self.class_flux_attrs[key].add(attr)
                if self._is_fluxes_container(val):
                    self.class_fluxes_attrs[key].add(attr)
        if not self.class_flux_attrs[key] and not self.class_fluxes_attrs[key]:
            return None
        return key

    def _class_for_expr(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            if node.id in self.class_flux_attrs or node.id in self.class_fluxes_attrs:
                return node.id
            return self.instance_classes.get(node.id)
        if isinstance(node, ast.Call):
            dyn = self._type_class(node)
            if dyn is not None:
                return dyn
            if isinstance(node.func, ast.Name):
                cls = node.func.id
                if cls in self.class_flux_attrs or cls in self.class_fluxes_attrs:
                    return cls
        return None

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.generic_visit(node)
        if (
            isinstance(node.value, ast.Name)
            and node.value.id in self.dict_cells
            and id(node) not in self._direct_dict_call_funcs
            and node.attr not in {"get", "keys", "values", "items", "copy"}
        ):
            self.dict_cells[node.value.id].opaque = True

    def _taint_container_dict_elts(self, elts: list[ast.AST]) -> None:
        for elt in elts:
            if isinstance(elt, ast.Name) and elt.id in self.dict_cells:
                self.dict_cells[elt.id].opaque = True

    def visit_List(self, node: ast.List) -> None:
        self.generic_visit(node)
        self._taint_container_dict_elts(node.elts)

    def visit_Tuple(self, node: ast.Tuple) -> None:
        self.generic_visit(node)
        self._taint_container_dict_elts(node.elts)

    def visit_Set(self, node: ast.Set) -> None:
        self.generic_visit(node)
        self._taint_container_dict_elts(node.elts)

    def visit_Dict(self, node: ast.Dict) -> None:
        self.generic_visit(node)
        for k, v in zip(node.keys, node.values):
            if k is not None and isinstance(v, ast.Name) and v.id in self.dict_cells:
                self.dict_cells[v.id].opaque = True

    def _record_obj_attr_mutation(self, obj_name: str, attr: str, value: ast.AST) -> None:
        if self._is_flux_expr(value):
            self.obj_flux_attrs.setdefault(obj_name, set()).add(attr)
            if (
                self._current_func_params
                and obj_name in self._current_func_params
                and self._current_func_attr_mutations is not None
            ):
                self._current_func_attr_mutations.append(
                    (self._current_func_params.index(obj_name), obj_name, attr, "flux")
                )
        if self._is_fluxes_container(value):
            self.obj_fluxes_attrs.setdefault(obj_name, set()).add(attr)
            if (
                self._current_func_params
                and obj_name in self._current_func_params
                and self._current_func_attr_mutations is not None
            ):
                self._current_func_attr_mutations.append(
                    (self._current_func_params.index(obj_name), obj_name, attr, "fluxes")
                )
        if self._value_returns_flux(value):
            self.obj_flux_call_attrs.setdefault(obj_name, set()).add(attr)
        self.obj_attr_assigned.setdefault(obj_name, set()).add(attr)
        depth = self._calls_until_flux(value)
        bucket = self.obj_attr_depth.setdefault(obj_name, {})
        if depth is not None and depth >= 1:
            previous = bucket.get(attr)
            bucket[attr] = depth if previous is None else min(previous, depth)
        else:
            bucket.pop(attr, None)

    def _record_class_self_attr(self, target: ast.AST, value: ast.AST) -> None:
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            self._record_obj_attr_mutation(target.value.id, target.attr, value)
        if (
            self._current_class_self is not None
            and isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == self._current_class_self[1]
        ):
            cls_name = self._current_class_self[0]
            if self._is_flux_expr(value):
                self.class_flux_attrs.setdefault(cls_name, set()).add(target.attr)
            if self._is_fluxes_container(value):
                self.class_fluxes_attrs.setdefault(cls_name, set()).add(target.attr)
            depth = self._calls_until_flux(value)
            if depth is not None and depth >= 1:
                bucket = self.class_attr_depth.setdefault(cls_name, {})
                previous = bucket.get(target.attr)
                bucket[target.attr] = depth if previous is None else min(previous, depth)

    def _resolve_container_mutator_target(self, node: ast.AST) -> str | None:
        if (
            isinstance(node, ast.Attribute)
            and node.attr in _CONTAINER_MUTATORS
            and isinstance(node.value, ast.Name)
        ):
            return node.value.id
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in self.getattr_names
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Name)
        ):
            attr = self._resolve_str(node.args[1])
            if attr in _CONTAINER_MUTATORS:
                return node.args[0].id
        if isinstance(node, ast.Name) and node.id in self.bound_container_mutators:
            return self.bound_container_mutators[node.id]
        return None

    def _taint_container_from_values(self, cname: str, values: list[ast.AST]) -> None:
        dst_is_param = bool(self._current_func_params and cname in self._current_func_params)
        dst_idx = self._current_func_params.index(cname) if dst_is_param and self._current_func_params else None
        for val in values:
            if self._contains_flux_expr(val):
                self.flux_containers.add(cname)
                if dst_idx is not None and self._current_func_container_mutations is not None:
                    self._current_func_container_mutations.append((dst_idx, cname, "const_flux", None, None))
            if self._contains_fluxes_container(val):
                self.fluxes_containers.add(cname)
                if dst_idx is not None and self._current_func_container_mutations is not None:
                    self._current_func_container_mutations.append((dst_idx, cname, "const_fluxes", None, None))
            if (
                dst_idx is not None
                and isinstance(val, ast.Name)
                and self._current_func_params
                and val.id in self._current_func_params
                and self._current_func_container_mutations is not None
            ):
                src_idx = self._current_func_params.index(val.id)
                self._current_func_container_mutations.append((dst_idx, cname, "param", src_idx, val.id))
            cbs_c = self._resolve_callables(val) or self._extract_container_callables(val)
            if cbs_c:
                self.callable_containers.setdefault(cname, []).extend(cbs_c)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        self._remember(node.targets, node.value)
        for target in node.targets:
            self._record_class_self_attr(target, node.value)
            if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
                tname = target.value.id
                cell = self._get_or_create_cell(tname)
                k = self._resolve_str(target.slice)
                if k is not None:
                    cell.keys.add(k)
                else:
                    cell.opaque = True
                self._taint_container_from_values(tname, [node.value])
        if self._is_surface_integral_call(node.value):
            self.surface_integral_assigned = True

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.generic_visit(node)
        if isinstance(node.target, ast.Name):
            tname = node.target.id
            if isinstance(node.op, ast.BitOr):
                cell = self._get_or_create_cell(tname)
                keys, opaque = self._extract_dict_keys(node.value)
                cell.keys.update(keys)
                if opaque:
                    cell.opaque = True
            self._taint_container_from_values(tname, [node.value])

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            self._remember([node.target], node.value)
            self._record_class_self_attr(node.target, node.value)
            if self._is_surface_integral_call(node.value):
                self.surface_integral_assigned = True

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self._remember([node.target], node.value)
        if self._is_surface_integral_call(node.value):
            self.surface_integral_assigned = True

    def _remember(self, targets: list[ast.AST], value: ast.AST) -> None:
        for target in targets:
            self._remember_target(target, value)

    def _remember_target(self, target: ast.AST, value: ast.AST) -> None:
        if isinstance(target, (ast.Tuple, ast.List)):
            if (
                isinstance(value, (ast.Tuple, ast.List))
                and len(target.elts) == len(value.elts)
                and not any(isinstance(elt, ast.Starred) for elt in target.elts)
            ):
                for t_elt, v_elt in zip(target.elts, value.elts):
                    self._remember_target(t_elt, v_elt)
                return
            t_names = [node.id for node in ast.walk(target) if isinstance(node, ast.Name)]
            self._clear_names_in_scope(t_names)
            if self._contains_flux_expr(value):
                self.flux_names.update(t_names)
            if self._contains_fluxes_container(value):
                self.fluxes_names.update(t_names)
            return
        if not isinstance(target, ast.Name):
            return
        name = target.id
        if isinstance(value, ast.Dict) or (
            isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "dict"
        ):
            self.dict_literals[name] = value
        elif isinstance(value, ast.Name) and value.id in self.dict_literals:
            self.dict_literals[name] = self.dict_literals[value.id]
        resolved_str = self._resolve_str(value)
        if resolved_str is not None:
            self.str_consts[name] = resolved_str
        else:
            self.str_consts.pop(name, None)
        if isinstance(value, ast.Name) and value.id in self.dict_cells:
            self.dict_cells[name] = self.dict_cells[value.id]
        else:
            keys, opaque = self._extract_dict_keys(value)
            self.dict_cells[name] = _DictCell(keys=keys, opaque=opaque)
        if isinstance(value, ast.Lambda):
            self.func_defs[name] = value
        elif isinstance(value, ast.Name) and value.id in self.func_defs:
            self.func_defs[name] = self.func_defs[value.id]
        else:
            cbs_ret = self._resolve_callables(value) if isinstance(value, (ast.Call, ast.Subscript)) else []
            if len(cbs_ret) == 1:
                self.func_defs[name] = cbs_ret[0]
            else:
                self.func_defs.pop(name, None)
        cbs_cont = self._extract_container_callables(value)
        if cbs_cont:
            self.callable_containers[name] = cbs_cont
        else:
            self.callable_containers.pop(name, None)
        if self._is_partial_call(value) and value.args and not self._is_flux_expr(value.args[0]):
            cbs_p = self._resolve_callables(value.args[0])
            if cbs_p:
                self.bound_partials[name] = (cbs_p, list(value.args[1:]), list(value.keywords))
            else:
                self.bound_partials.pop(name, None)
        elif isinstance(value, ast.Name) and value.id in self.bound_partials:
            self.bound_partials[name] = self.bound_partials[value.id]
        else:
            self.bound_partials.pop(name, None)
        ctor = self._type_constructor(value)
        if ctor is not None:
            dyn = self._type_class(ctor)
            if dyn is not None:
                self.class_flux_attrs[name] = set(self.class_flux_attrs[dyn])
                self.class_fluxes_attrs[name] = set(self.class_fluxes_attrs[dyn])
                self.dynamic_class_aliases.add(name)
        elif name in self.dynamic_class_aliases:
            self.class_flux_attrs.pop(name, None)
            self.class_fluxes_attrs.pop(name, None)
            self.dynamic_class_aliases.discard(name)
        inst_cls = self._class_for_expr(value) if isinstance(value, ast.Call) else None
        if inst_cls is not None:
            self.instance_classes[name] = inst_cls
        elif isinstance(value, ast.Name) and value.id in self.instance_classes:
            self.instance_classes[name] = self.instance_classes[value.id]
        else:
            self.instance_classes.pop(name, None)
        spec = self._namedtuple_spec(value)
        if spec is not None:
            self.namedtuple_fields[name] = spec
        elif isinstance(value, ast.Name) and value.id in self.namedtuple_fields:
            self.namedtuple_fields[name] = list(self.namedtuple_fields[value.id])
        if isinstance(value, ast.Call):
            for field in self._namedtuple_flux_fields(value):
                self.obj_flux_attrs.setdefault(name, set()).add(field)
        if (isinstance(value, ast.Attribute) and value.attr == "namedtuple") or (
            isinstance(value, ast.Name) and value.id in self.namedtuple_names
        ):
            self.namedtuple_names.add(name)
        if mut_cname := self._resolve_container_mutator_target(value):
            self.bound_container_mutators[name] = mut_cname
        else:
            self.bound_container_mutators.pop(name, None)
        if self._is_starmap_call(value):
            self.pending_starmaps[name] = (value.args[0], value.args[1])
        elif isinstance(value, ast.Name) and value.id in self.pending_starmaps:
            self.pending_starmaps[name] = self.pending_starmaps[value.id]
        else:
            self.pending_starmaps.pop(name, None)
        if isinstance(value, ast.Name) and value.id in self.setattr_names:
            self.setattr_names.add(name)
        else:
            self.setattr_names.discard(name)
        if (isinstance(value, ast.Name) and value.id in self.starmap_names) or (
            isinstance(value, ast.Attribute) and value.attr == "starmap"
        ):
            self.starmap_names.add(name)
        else:
            self.starmap_names.discard(name)
        if isinstance(value, ast.Name) and value.id in self.map_names:
            self.map_names.add(name)
        else:
            self.map_names.discard(name)
        if _public_arguments_receiver(value) or (
            isinstance(value, ast.Name) and value.id in self.argument_names
        ):
            self.argument_names.add(name)
        if isinstance(value, ast.Name) and value.id in self.getattr_names:
            self.getattr_names.add(name)
        else:
            self.getattr_names.discard(name)
        if (isinstance(value, ast.Name) and value.id in self.partial_names) or (
            isinstance(value, ast.Attribute) and value.attr == "partial"
        ):
            self.partial_names.add(name)
        else:
            self.partial_names.discard(name)
        if self._is_fluxes_container(value):
            self.fluxes_names.add(name)
        else:
            self.fluxes_names.discard(name)
        if self._is_flux_expr(value):
            self.flux_names.add(name)
        else:
            self.flux_names.discard(name)
        if not self._is_flux_expr(value) and self._contains_flux_expr(value):
            self.flux_containers.add(name)
        else:
            self.flux_containers.discard(name)
        if not self._is_fluxes_container(value) and self._contains_fluxes_container(value):
            self.fluxes_containers.add(name)
        else:
            self.fluxes_containers.discard(name)
        self._remember_callable_depth(name, value)
