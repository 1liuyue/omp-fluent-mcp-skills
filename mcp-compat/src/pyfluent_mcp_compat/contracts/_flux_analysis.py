"""Flux/fluxes container and callable-depth analysis mixin."""
from __future__ import annotations

import ast
from typing import Any

from ._rules import _FLUX_REPORT_COMMANDS, _ITER_WRAPPERS, _TRUTHY_NAMES, _attribute_name


class _FluxAnalysisMixin:
    def _is_iter_wrapper_call(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        return (
            (isinstance(func, ast.Name) and func.id in _ITER_WRAPPERS)
            or (isinstance(func, ast.Attribute) and func.attr in {"chain", "islice"})
        )

    def _is_starmap_call(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call) or len(node.args) < 2:
            return False
        func = node.func
        return (
            (isinstance(func, ast.Name) and func.id in self.starmap_names)
            or (isinstance(func, ast.Attribute) and func.attr == "starmap")
        )

    @staticmethod
    def _call_arg_values(node: ast.Call) -> list[ast.AST]:
        return [*node.args, *(kw.value for kw in node.keywords)]

    def _call_propagates_flux(self, node: ast.Call) -> bool:
        if self._is_flux_expr(node.func):
            return False
        if isinstance(node.func, ast.Name) and node.func.id in self.getattr_names:
            return False
        return any(self._contains_flux_expr(arg) for arg in self._call_arg_values(node))

    def _call_propagates_fluxes(self, node: ast.Call) -> bool:
        if self._is_flux_expr(node.func):
            return False
        if isinstance(node.func, ast.Name) and node.func.id in self.getattr_names:
            return False
        return any(self._contains_fluxes_container(arg) for arg in self._call_arg_values(node))

    def _proven_falsy(self, node: ast.AST) -> bool:
        if isinstance(node, ast.NamedExpr):
            return self._proven_falsy(node.value)
        if isinstance(node, ast.Constant):
            return not bool(node.value)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)) and not node.elts:
            return True
        if isinstance(node, ast.Dict) and not node.keys:
            return True
        return False

    def _proven_truthy(self, node: ast.AST) -> bool:
        if isinstance(node, ast.NamedExpr):
            return self._proven_truthy(node.value)
        if isinstance(node, ast.Constant):
            return bool(node.value)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)) and bool(node.elts):
            return True
        if isinstance(node, ast.Dict) and any(key is not None for key in node.keys):
            return True
        if isinstance(node, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
            return True
        if isinstance(node, ast.Name) and (node.id in _TRUTHY_NAMES or node.id in self.func_defs):
            return True
        return self._is_flux_expr(node) or self._is_fluxes_container(node)

    def _ifexp_results(self, node: ast.IfExp) -> list[ast.AST]:
        if isinstance(node.test, ast.Constant):
            return [node.body if node.test.value else node.orelse]
        return [node.body, node.orelse]

    def _bool_results(self, node: ast.BoolOp) -> list[ast.AST]:
        chosen: list[ast.AST] = []
        if isinstance(node.op, ast.And):
            for index, value in enumerate(node.values):
                if self._proven_falsy(value):
                    chosen.append(value)
                    return chosen
                if self._proven_truthy(value):
                    continue
                chosen.append(value)
                chosen.extend(node.values[index + 1 :])
                return chosen
            if node.values:
                chosen.append(node.values[-1])
            return chosen
        for index, value in enumerate(node.values):
            if self._proven_falsy(value):
                continue
            chosen.append(value)
            if self._proven_truthy(value):
                return chosen
            chosen.extend(node.values[index + 1 :])
            return chosen
        return chosen

    def _expr_is_flux(self, node: ast.AST) -> bool:
        if isinstance(node, ast.IfExp):
            return any(self._is_flux_expr(item) for item in self._ifexp_results(node))
        if isinstance(node, ast.BoolOp):
            return any(self._is_flux_expr(item) for item in self._bool_results(node))
        if isinstance(node, ast.NamedExpr):
            return self._is_flux_expr(node.value)
        return False

    def _expr_contains_flux(self, node: ast.AST) -> bool:
        if isinstance(node, ast.IfExp):
            return any(self._contains_flux_expr(item) for item in self._ifexp_results(node))
        if isinstance(node, ast.BoolOp):
            return any(self._contains_flux_expr(item) for item in self._bool_results(node))
        if isinstance(node, ast.NamedExpr):
            return self._contains_flux_expr(node.value)
        if isinstance(node, ast.Starred):
            return self._contains_flux_expr(node.value)
        return False

    def _expr_is_fluxes(self, node: ast.AST) -> bool:
        if isinstance(node, ast.IfExp):
            return any(self._is_fluxes_container(item) for item in self._ifexp_results(node))
        if isinstance(node, ast.BoolOp):
            return any(self._is_fluxes_container(item) for item in self._bool_results(node))
        if isinstance(node, ast.NamedExpr):
            return self._is_fluxes_container(node.value)
        return False

    def _expr_contains_fluxes(self, node: ast.AST) -> bool:
        if isinstance(node, ast.IfExp):
            return any(self._contains_fluxes_container(item) for item in self._ifexp_results(node))
        if isinstance(node, ast.BoolOp):
            return any(self._contains_fluxes_container(item) for item in self._bool_results(node))
        if isinstance(node, ast.NamedExpr):
            return self._contains_fluxes_container(node.value)
        if isinstance(node, ast.Starred):
            return self._contains_fluxes_container(node.value)
        return False

    def _is_fluxes_container(self, node: ast.AST) -> bool:
        if _attribute_name(node) == "fluxes":
            return True
        if isinstance(node, ast.Name) and node.id in self.fluxes_names:
            return True
        if isinstance(node, ast.Attribute):
            owner_cls = self._class_for_expr(node.value)
            if owner_cls and node.attr in self.class_fluxes_attrs.get(owner_cls, ()):
                return True
            if isinstance(node.value, ast.Name) and node.value.id in self.obj_fluxes_attrs:
                attrs = self.obj_fluxes_attrs[node.value.id]
                if node.attr in attrs or "<dynamic>" in attrs:
                    return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in self.getattr_names
            and len(node.args) >= 2
            and self._resolve_str(node.args[1]) == "fluxes"
        ):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"pop", "get"}
            and self._contains_fluxes_container(node.func.value)
        ):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Lambda) and self._is_fluxes_container(node.func.body):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.fluxes_returning_funcs:
            return True
        if isinstance(node, ast.Call) and self._call_propagates_fluxes(node):
            return True
        if self._expr_is_fluxes(node):
            return True
        return False

    def _is_partial_call(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        return (
            (isinstance(func, ast.Name) and func.id in self.partial_names)
            or (isinstance(func, ast.Attribute) and func.attr == "partial")
        )

    def _callable_returns_flux(self, node: ast.AST) -> bool:
        marker = id(node)
        if marker in self._flux_return_stack:
            return False
        self._flux_return_stack.add(marker)
        try:
            if isinstance(node, ast.Lambda):
                return self._is_flux_expr(node.body)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node.name in self.flux_returning_funcs
            return False
        finally:
            self._flux_return_stack.discard(marker)

    def _value_returns_flux(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name) and node.id in self.flux_returning_funcs:
            return True
        return any(self._callable_returns_flux(cb) for cb in self._resolve_callables(node))

    def _instance_class(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return self.instance_classes.get(node.id)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in self.class_flux_attrs or node.func.id in {
                *self.class_subscript_flux,
                *self.class_call_flux,
                *self.class_iter_flux,
            }:
                return node.func.id
        return None

    def _callee_returns_flux(self, func: ast.AST) -> bool:
        if any(self._callable_returns_flux(cb) for cb in self._resolve_callables(func)):
            return True
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.attr in self.obj_flux_call_attrs.get(func.value.id, ()):
                return True
        if self._is_partial_call(func) and func.args:
            if any(self._callable_returns_flux(cb) for cb in self._resolve_callables(func.args[0])):
                return True
        if isinstance(func, ast.Name) and func.id in self.bound_partials:
            cbs, _, _ = self.bound_partials[func.id]
            if any(self._callable_returns_flux(cb) for cb in cbs):
                return True
        cls = self._instance_class(func)
        return cls is not None and cls in self.class_call_flux

    def _subscript_returns_flux(self, node: ast.Subscript) -> bool:
        cls = self._instance_class(node.value)
        return cls is not None and cls in self.class_subscript_flux

    def _is_namedtuple_ctor(self, func: ast.AST) -> bool:
        if isinstance(func, ast.Attribute):
            return func.attr == "namedtuple"
        return isinstance(func, ast.Name) and func.id in self.namedtuple_names

    def _namedtuple_spec(self, node: ast.AST) -> list[str] | None:
        if not isinstance(node, ast.Call) or not self._is_namedtuple_ctor(node.func) or len(node.args) < 2:
            return None
        spec = node.args[1]
        if isinstance(spec, ast.Constant) and isinstance(spec.value, str):
            return [part for part in spec.value.replace(",", " ").split() if part]
        if isinstance(spec, (ast.List, ast.Tuple)):
            names: list[str] = []
            for elt in spec.elts:
                if not isinstance(elt, ast.Constant) or not isinstance(elt.value, str):
                    return None
                names.append(elt.value)
            return names
        return None

    def _namedtuple_flux_fields(self, node: ast.Call) -> set[str]:
        if not isinstance(node.func, ast.Name):
            return set()
        fields = self.namedtuple_fields.get(node.func.id)
        if not fields:
            return set()
        found: set[str] = set()
        for index, arg in enumerate(node.args):
            if index < len(fields) and self._is_flux_expr(arg):
                found.add(fields[index])
        for kw in node.keywords:
            if kw.arg in fields and self._is_flux_expr(kw.value):
                found.add(kw.arg)
        return found

    def _is_flux_expr(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.flux_names
        if isinstance(node, ast.Attribute):
            if node.attr == "mass_flow":
                return True
            if node.attr in _FLUX_REPORT_COMMANDS and self._is_fluxes_container(node.value):
                return True
            if node.attr == "func" and self._is_flux_expr(node.value):
                return True
            owner_cls = self._class_for_expr(node.value)
            if owner_cls and node.attr in self.class_flux_attrs.get(owner_cls, ()):
                return True
            if isinstance(node.value, ast.Name) and node.value.id in self.obj_flux_attrs:
                attrs = self.obj_flux_attrs[node.value.id]
                if node.attr in attrs or "<dynamic>" in attrs:
                    return True
            if isinstance(node.value, ast.Call) and node.attr in self._namedtuple_flux_fields(node.value):
                return True
            return False
        if self._getattr_flux_target(node) is not None:
            return True
        if isinstance(node, ast.Subscript):
            if self._subscript_returns_flux(node):
                return True
            if self._defaultdict_result_depth(node.value) == 0:
                return True
            if self._element_depth(node.value) == 0:
                return True
            if self._is_fluxes_container(node.value):
                key = self._resolve_str(node.slice)
                return key is None or key == "mass_flow" or key in _FLUX_REPORT_COMMANDS
            return self._contains_flux_expr(node.value)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"pop", "get"}
            and self._contains_flux_expr(node.func.value)
        ):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Lambda) and self._is_flux_expr(node.func.body):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.flux_returning_funcs:
            return True
        if isinstance(node, ast.Call) and self._callee_returns_flux(node.func):
            return True
        if isinstance(node, ast.Call) and self._calls_until_flux(node.func) == 1:
            return True
        if self._is_partial_call(node) and node.args and self._is_flux_expr(node.args[0]):
            return True
        if isinstance(node, ast.Call) and self._call_propagates_flux(node):
            return True
        if self._expr_is_flux(node):
            return True
        return False

    def _contains_flux_expr(self, node: ast.AST) -> bool:
        if self._is_flux_expr(node):
            return True
        if isinstance(node, ast.Name):
            return node.id in self.flux_containers
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return any(self._contains_flux_expr(elt) for elt in node.elts)
        if isinstance(node, ast.Dict):
            return any(self._contains_flux_expr(val) for val in node.values)
        if isinstance(node, ast.BinOp):
            return self._contains_flux_expr(node.left) or self._contains_flux_expr(node.right)
        if isinstance(node, ast.Subscript):
            return self._contains_flux_expr(node.value)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self._contains_flux_expr(node.elt) or any(
                self._contains_flux_expr(gen.iter) for gen in node.generators
            )
        if isinstance(node, ast.DictComp):
            return self._contains_flux_expr(node.value) or any(
                self._contains_flux_expr(gen.iter) for gen in node.generators
            )
        if self._is_iter_wrapper_call(node) and any(self._contains_flux_expr(a) for a in node.args):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Lambda) and self._contains_flux_expr(node.func.body):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.flux_container_returning_funcs:
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"values", "items", "copy"}
        ):
            return self._contains_flux_expr(node.func.value)
        if isinstance(node, ast.Call) and self._call_propagates_flux(node):
            return True
        if self._expr_contains_flux(node):
            return True
        if isinstance(node, (ast.Call, ast.Name)):
            cls = self._instance_class(node)
            if cls is not None and cls in self.class_iter_flux:
                return True
        return False

    def _contains_fluxes_container(self, node: ast.AST) -> bool:
        if self._is_fluxes_container(node):
            return True
        if isinstance(node, ast.Name):
            return node.id in self.fluxes_containers
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return any(self._contains_fluxes_container(elt) for elt in node.elts)
        if isinstance(node, ast.Dict):
            return any(self._contains_fluxes_container(val) for val in node.values)
        if isinstance(node, ast.BinOp):
            return self._contains_fluxes_container(node.left) or self._contains_fluxes_container(node.right)
        if isinstance(node, ast.Subscript):
            return self._contains_fluxes_container(node.value)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self._contains_fluxes_container(node.elt) or any(
                self._contains_fluxes_container(gen.iter) for gen in node.generators
            )
        if isinstance(node, ast.DictComp):
            return self._contains_fluxes_container(node.value) or any(
                self._contains_fluxes_container(gen.iter) for gen in node.generators
            )
        if self._is_iter_wrapper_call(node) and any(self._contains_fluxes_container(a) for a in node.args):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Lambda) and self._contains_fluxes_container(node.func.body):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.fluxes_container_returning_funcs:
            return True
        if isinstance(node, ast.Call) and self._call_propagates_fluxes(node):
            return True
        if self._expr_contains_fluxes(node):
            return True
        return False

    def _extract_container_callables(
        self, node: ast.AST
    ) -> list[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda]:
        found: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda] = []
        if isinstance(node, ast.Name):
            found.extend(self.callable_containers.get(node.id, ()))
        elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            for elt in node.elts:
                found.extend(self._resolve_callables(elt))
        elif isinstance(node, ast.Dict):
            for val in node.values:
                found.extend(self._resolve_callables(val))
        elif isinstance(node, ast.BinOp):
            found.extend(self._extract_container_callables(node.left))
            found.extend(self._extract_container_callables(node.right))
        return found

    def _resolve_callables(
        self, node: ast.AST
    ) -> list[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda]:
        if isinstance(node, ast.Lambda):
            return [node]
        if isinstance(node, ast.Name) and node.id in self.func_defs:
            return [self.func_defs[node.id]]
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in self.func_returns
        ):
            return list(self.func_returns[node.func.id])
        if isinstance(node, ast.Subscript):
            return self._extract_container_callables(node.value)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"pop", "get"}
        ):
            return self._extract_container_callables(node.func.value)
        return []

    def _getattr_flux_target(self, node: ast.AST) -> tuple[str, bool] | None:
        if (
            not isinstance(node, ast.Call)
            or not isinstance(node.func, ast.Name)
            or node.func.id not in self.getattr_names
            or len(node.args) < 2
        ):
            return None
        attr = self._resolve_str(node.args[1])
        if attr == "func" and self._is_flux_expr(node.args[0]):
            return "func", False
        owner_cls = self._class_for_expr(node.args[0])
        if owner_cls and owner_cls in self.class_flux_attrs:
            cls_attrs = self.class_flux_attrs[owner_cls]
            if attr is None or attr in cls_attrs:
                return (attr or "<dynamic>"), False
        if isinstance(node.args[0], ast.Name) and node.args[0].id in self.obj_flux_attrs:
            obj_attrs = self.obj_flux_attrs[node.args[0].id]
            if attr is None or attr in obj_attrs or "<dynamic>" in obj_attrs:
                return (attr or "<dynamic>"), False
        under_fluxes = self._is_fluxes_container(node.args[0])
        if attr is None:
            return ("<dynamic>", True) if under_fluxes else None
        if attr == "mass_flow" or (attr in _FLUX_REPORT_COMMANDS and under_fluxes):
            return attr, under_fluxes
        return None
