"""Callable-depth and container-element depth analysis mixin."""
from __future__ import annotations

import ast
from typing import Any

from ._rules import _FLUX_REPORT_COMMANDS, _attribute_name


class _DepthAnalysisMixin:
    def _min_depth(self, depths: list[int | None]) -> int | None:
        found = [depth for depth in depths if depth is not None]
        if not found:
            return None
        return min(found)

    def _is_defaultdict_call(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        return (isinstance(func, ast.Name) and func.id in self.defaultdict_names) or (
            isinstance(func, ast.Attribute) and func.attr == "defaultdict"
        )

    def _is_repeating_call(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call) or not node.args:
            return False
        func = node.func
        return (isinstance(func, ast.Attribute) and func.attr in {"repeat", "cycle"}) or (
            isinstance(func, ast.Name) and func.id in {"repeat", "cycle"}
        )

    def _is_depth_unwrap(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call) or not node.args:
            return False
        func = node.func
        names = {"list", "tuple", "set", "frozenset", "reversed", "iter", "sorted"}
        return (isinstance(func, ast.Name) and func.id in names) or (
            isinstance(func, ast.Attribute) and func.attr in {"chain", "islice"}
        )

    def _defaultdict_result_depth(self, node: ast.AST) -> int | None:
        if isinstance(node, ast.Name):
            return self.defaultdict_depth.get(node.id)
        if self._is_defaultdict_call(node) and isinstance(node, ast.Call) and node.args:
            depth = self._calls_until_flux(node.args[0])
            if depth is not None and depth >= 1:
                return depth - 1
        return None

    def _namedtuple_field_depths(self, node: ast.Call) -> dict[str, int]:
        if not isinstance(node.func, ast.Name):
            return {}
        fields = self.namedtuple_fields.get(node.func.id)
        if not fields:
            return {}
        found: dict[str, int] = {}
        paired: list[tuple[str, ast.AST]] = []
        for index, arg in enumerate(node.args):
            if index < len(fields):
                paired.append((fields[index], arg))
        for kw in node.keywords:
            if kw.arg in fields:
                paired.append((kw.arg, kw.value))
        for field, arg in paired:
            depth = self._calls_until_flux(arg)
            if depth is not None and depth >= 1:
                found[field] = depth
        return found

    def _attribute_call_depth(self, node: ast.Attribute) -> int | None:
        if isinstance(node.value, ast.Name) and node.attr in self.obj_attr_assigned.get(node.value.id, ()):
            return self.obj_attr_depth.get(node.value.id, {}).get(node.attr)
        if isinstance(node.value, ast.Name):
            fields = self.nt_field_depth.get(node.value.id)
            if fields and node.attr in fields:
                return fields[node.attr]
            if node.attr in self.obj_flux_call_attrs.get(node.value.id, ()):
                return 1
        if isinstance(node.value, ast.Call) and node.attr in self._namedtuple_field_depths(node.value):
            return self._namedtuple_field_depths(node.value)[node.attr]
        cls = self._class_for_expr(node.value) or self._instance_class(node.value)
        if cls is not None:
            bucket = self.class_attr_depth.get(cls)
            if bucket and node.attr in bucket:
                return bucket[node.attr]
        return None

    def _getattr_call_depth(self, node: ast.Call) -> int | None:
        if (
            not isinstance(node.func, ast.Name)
            or node.func.id not in self.getattr_names
            or len(node.args) < 2
        ):
            return None
        attr = self._resolve_str(node.args[1])
        if attr is None:
            return None
        return self._attribute_call_depth(ast.Attribute(value=node.args[0], attr=attr, ctx=ast.Load()))

    def _elt_value_depth(self, node: ast.AST) -> int | None:
        if isinstance(node, ast.Starred):
            return self._element_depth(node.value)
        return self._calls_until_flux(node)

    def _element_depth(self, node: ast.AST) -> int | None:
        marker = id(node)
        if marker in self._flux_depth_stack:
            return None
        self._flux_depth_stack.add(marker)
        try:
            return self._element_depth_body(node)
        finally:
            self._flux_depth_stack.discard(marker)

    def _element_depth_body(self, node: ast.AST) -> int | None:
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return self._min_depth([self._elt_value_depth(elt) for elt in node.elts])
        if isinstance(node, ast.Dict):
            return self._min_depth([self._calls_until_flux(val) for val in node.values])
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self._calls_until_flux(node.elt)
        if isinstance(node, ast.DictComp):
            return self._calls_until_flux(node.value)
        if isinstance(node, ast.Name):
            return self.container_elem_depth.get(node.id)
        if isinstance(node, ast.Starred):
            return self._element_depth(node.value)
        if isinstance(node, ast.IfExp):
            return self._min_depth([self._element_depth(item) for item in self._ifexp_results(node)])
        if isinstance(node, ast.NamedExpr):
            return self._element_depth(node.value)
        if isinstance(node, ast.BinOp):
            return self._min_depth([self._element_depth(node.left), self._element_depth(node.right)])
        if not isinstance(node, ast.Call):
            return None
        if isinstance(node.func, ast.Name) and node.func.id in self.yield_value_depth:
            return self.yield_value_depth[node.func.id]
        if isinstance(node.func, ast.Name) and node.func.id in self.return_elem_depth:
            return self.return_elem_depth[node.func.id]
        if self._is_repeating_call(node):
            return self._calls_until_flux(node.args[0])
        if self._is_depth_unwrap(node):
            return self._min_depth([self._element_depth(arg) for arg in node.args])
        cls = self._instance_class(node)
        if cls is None and isinstance(node.func, ast.Name) and node.func.id in self.class_iter_elem_depth:
            cls = node.func.id
        if cls is not None and cls in self.class_iter_flux:
            return 0
        if cls is not None and cls in self.class_iter_elem_depth:
            return self.class_iter_elem_depth[cls]
        return None

    def _calls_until_flux(self, node: ast.AST | None) -> int | None:
        if node is None:
            return None
        marker = id(node)
        if marker in self._flux_depth_stack:
            return None
        self._flux_depth_stack.add(marker)
        try:
            if not isinstance(node, ast.Call) and self._is_flux_expr(node):
                return 0
            return self._calls_until_flux_body(node)
        finally:
            self._flux_depth_stack.discard(marker)

    def _calls_until_flux_body(self, node: ast.AST) -> int | None:
        if isinstance(node, ast.Name):
            if node.id in self.func_call_depth:
                return self.func_call_depth[node.id]
            if node.id in self.flux_returning_funcs:
                return 1
            callback = self.func_defs.get(node.id)
            if isinstance(callback, ast.Lambda):
                body = self._calls_until_flux(callback.body)
                return None if body is None else body + 1
            cls = self.instance_classes.get(node.id)
            if cls is not None and cls in self.class_call_flux:
                return 1
            if cls is not None and cls in self.class_call_result_depth:
                return self.class_call_result_depth[cls] + 1
            return None
        if isinstance(node, ast.Lambda):
            body = self._calls_until_flux(node.body)
            return None if body is None else body + 1
        if isinstance(node, ast.Attribute):
            return self._attribute_call_depth(node)
        if isinstance(node, ast.Subscript):
            factory = self._defaultdict_result_depth(node.value)
            if factory is not None:
                return factory
            if self._subscript_returns_flux(node):
                return 0
            cls = self._instance_class(node.value) or self._class_for_expr(node.value)
            if cls is not None and cls in self.class_subscript_depth:
                return self.class_subscript_depth[cls]
            return self._element_depth(node.value)
        if isinstance(node, ast.IfExp):
            return self._min_depth([self._calls_until_flux(item) for item in self._ifexp_results(node)])
        if isinstance(node, ast.BoolOp):
            return self._min_depth([self._calls_until_flux(item) for item in self._bool_results(node)])
        if isinstance(node, ast.NamedExpr):
            return self._calls_until_flux(node.value)
        if not isinstance(node, ast.Call):
            return None
        got = self._getattr_call_depth(node)
        if got is not None:
            return got
        if self._is_partial_call(node) and node.args:
            wrapped = self._calls_until_flux(node.args[0])
            if wrapped is None:
                return None
            return 1 if wrapped == 0 else wrapped
        if isinstance(node.func, ast.Name) and node.func.id == "next" and node.args:
            return self._element_depth(node.args[0])
        if isinstance(node.func, ast.Name) and (
            node.func.id in self.class_call_flux or node.func.id in self.class_call_result_depth
        ):
            if node.func.id in self.class_call_flux:
                return 1
            return self.class_call_result_depth[node.func.id] + 1
        func_depth = self._calls_until_flux(node.func)
        if func_depth is not None and func_depth >= 1:
            return func_depth - 1
        return None

    def _value_has_callable_depth(self, node: ast.AST) -> bool:
        depth = self._calls_until_flux(node)
        if depth is not None and depth >= 1:
            return True
        elem = self._element_depth(node)
        if elem is not None and elem >= 1:
            return True
        if self._defaultdict_result_depth(node) is not None:
            return True
        if isinstance(node, ast.Call) and self._namedtuple_field_depths(node):
            return True
        cls = None
        if isinstance(node, ast.Call):
            cls = self._class_for_expr(node)
        elif isinstance(node, ast.Name):
            cls = self.instance_classes.get(node.id)
        return cls is not None and cls in self.class_attr_depth

    def _bind_callable_depth(self, name: str, value: ast.AST) -> None:
        depth = self._calls_until_flux(value)
        if depth is not None and depth >= 1:
            self.func_call_depth[name] = depth
        elem = self._element_depth(value)
        if elem is not None and elem >= 1:
            self.container_elem_depth[name] = elem
        factory = self._defaultdict_result_depth(value)
        if factory is not None:
            self.defaultdict_depth[name] = factory
        elif isinstance(value, ast.Name) and value.id in self.defaultdict_depth:
            self.defaultdict_depth[name] = self.defaultdict_depth[value.id]
        if isinstance(value, ast.Call):
            fields = self._namedtuple_field_depths(value)
            if fields:
                self.nt_field_depth[name] = fields
            cls = self._class_for_expr(value)
            if cls is not None:
                self.instance_classes[name] = cls
        elif isinstance(value, ast.Name):
            if value.id in self.nt_field_depth:
                self.nt_field_depth[name] = dict(self.nt_field_depth[value.id])
            if value.id in self.instance_classes:
                self.instance_classes[name] = self.instance_classes[value.id]

    def _remember_callable_depth(self, name: str, value: ast.AST) -> None:
        depth = self._calls_until_flux(value)
        if depth is not None and depth >= 1:
            self.func_call_depth[name] = depth
        else:
            self.func_call_depth.pop(name, None)
        elem = self._element_depth(value)
        if elem is not None and elem >= 1:
            self.container_elem_depth[name] = elem
        else:
            self.container_elem_depth.pop(name, None)
        factory = self._defaultdict_result_depth(value)
        if factory is not None:
            self.defaultdict_depth[name] = factory
        else:
            self.defaultdict_depth.pop(name, None)
        if isinstance(value, ast.Call) and self._namedtuple_field_depths(value):
            self.nt_field_depth[name] = self._namedtuple_field_depths(value)
        elif isinstance(value, ast.Name) and value.id in self.nt_field_depth:
            self.nt_field_depth[name] = dict(self.nt_field_depth[value.id])
        else:
            self.nt_field_depth.pop(name, None)
        if isinstance(value, ast.Name) and value.id in self.yield_value_depth:
            self.yield_value_depth[name] = self.yield_value_depth[value.id]
        else:
            self.yield_value_depth.pop(name, None)
        if isinstance(value, ast.Name) and value.id in self.return_elem_depth:
            self.return_elem_depth[name] = self.return_elem_depth[value.id]
        else:
            self.return_elem_depth.pop(name, None)
        if self._current_class_name is not None and self._current_class_self is None:
            bucket = self.class_attr_depth.setdefault(self._current_class_name, {})
            if depth is not None and depth >= 1:
                previous = bucket.get(name)
                bucket[name] = depth if previous is None else min(previous, depth)
            else:
                bucket.pop(name, None)

    def _note_return_depth(self, value: ast.AST) -> None:
        if self._current_func_flux_ret is None:
            return
        depth = self._calls_until_flux(value)
        if depth is not None:
            previous = self._current_return_depth
            self._current_return_depth = depth if previous is None else min(previous, depth)
        elem = self._element_depth(value)
        if elem is not None and elem >= 1:
            previous_elem = self._current_return_elem_depth
            self._current_return_elem_depth = elem if previous_elem is None else min(previous_elem, elem)

    def _note_yield_depth(self, depth: int | None) -> None:
        if depth is None or self._current_func_flux_ret is None:
            return
        previous = self._current_yield_depth
        self._current_yield_depth = depth if previous is None else min(previous, depth)

    def _store_func_depth(
        self,
        name: str,
        ret_depth: int | None,
        ret_elem: int | None,
        yield_depth: int | None,
        *,
        on_class: bool,
    ) -> None:
        if ret_depth is not None:
            self.func_call_depth[name] = ret_depth + 1
        else:
            self.func_call_depth.pop(name, None)
        if ret_elem is not None:
            self.return_elem_depth[name] = ret_elem
        else:
            self.return_elem_depth.pop(name, None)
        if yield_depth is not None:
            self.yield_value_depth[name] = yield_depth
        else:
            self.yield_value_depth.pop(name, None)
        if not on_class or self._current_class_self is None:
            return
        cls_name = self._current_class_self[0]
        bucket = self.class_attr_depth.setdefault(cls_name, {})
        if ret_depth is None:
            bucket.pop(name, None)
        else:
            depth = ret_depth + 1
            previous = bucket.get(name)
            bucket[name] = depth if previous is None else min(previous, depth)
        if name == "__getitem__" and ret_depth is not None and ret_depth >= 1:
            previous_sub = self.class_subscript_depth.get(cls_name)
            self.class_subscript_depth[cls_name] = (
                ret_depth if previous_sub is None else min(previous_sub, ret_depth)
            )
        if name == "__call__" and ret_depth is not None and ret_depth >= 1:
            previous_call = self.class_call_result_depth.get(cls_name)
            self.class_call_result_depth[cls_name] = (
                ret_depth if previous_call is None else min(previous_call, ret_depth)
            )
        if name == "__iter__" and yield_depth is not None and yield_depth >= 1:
            previous_iter = self.class_iter_elem_depth.get(cls_name)
            self.class_iter_elem_depth[cls_name] = (
                yield_depth if previous_iter is None else min(previous_iter, yield_depth)
            )

    def _bind_iter_names(self, names: list[str], iter_node: ast.AST) -> None:
        elem = self._element_depth(iter_node)
        if elem is None or elem < 1:
            return
        for name in names:
            self.func_call_depth[name] = elem
