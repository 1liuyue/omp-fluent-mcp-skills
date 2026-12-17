"""Settings inspection, exposure-level, targeted context and API search mixin."""
from __future__ import annotations

import ast
import asyncio
import hashlib
import os
import re
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ansys.fluent.mcp.common.errors import (
    BackendUnavailableError,
    InvalidArgumentsError,
    NotConnectedError,
    UpstreamError,
)
from ansys.fluent.mcp.common.validation import validate_python_source

from .catalog import choose_catalog_policy
from .contracts import (
    _WORKFLOW_METHODS,
    _calls_attr,
    contract_error,
    contract_violations,
    contract_warnings,
)
from .error_receipt import error_envelope, recovery_directive
from .error_receipt_typed import ReceiptError
from .upstream import arm_solver_adoption, is_detached


class CatalogUnavailableError(BackendUnavailableError, ReceiptError):
    """Catalog search is disabled; the producer declares class and recovery."""

    error_class = "unavailable"
    recovery = recovery_directive(
        "fix_arguments",
        hint=(
            "use live probes, supply a versioned external catalog, or set "
            "OMP_PYFLUENT_ENABLE_MERGED_CATALOG=1"
        ),
    )


def _path_probe_error(exc: BaseException) -> dict[str, Any]:
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "error_code": "path_probe_failed",
        "error_class": "probe",
        "exists": None,
        "is_active": None,
    }


class SettingsInspectionMixin:
    async def probe_path(self, paths: list[str]) -> dict[str, dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        for path in paths:
            try:
                results.update(await super().probe_path([path]))
            except Exception as exc:
                results[path] = {
                    "exists": None,
                    "is_active": None,
                    "is_user_creatable": None,
                    "kind": "unknown",
                    "error_code": "path_probe_failed",
                    "error_class": "probe",
                    "error": f"{type(exc).__name__}: {exc}",
                }
        return results

    async def wildcard_baseline(self) -> dict[str, Any]:
        """Single-round-trip baseline snapshot of models, materials, BCs, zones, and methods."""
        from .serialization import jsonable

        solver = self._require()

        def _snap(obj: Any) -> Any:
            swu = getattr(obj, "state_with_units", None)
            if callable(swu):
                try:
                    return jsonable(swu(), max_items=100, max_depth=4)
                except Exception:  # noqa: BLE001
                    pass
            gs = getattr(obj, "get_state", None)
            if callable(gs):
                try:
                    return jsonable(gs(), max_items=100, max_depth=4)
                except Exception:  # noqa: BLE001
                    pass
            return None

        def run() -> dict[str, Any]:
            settings = solver.settings
            setup = getattr(settings, "setup", None)
            solution = getattr(settings, "solution", None)
            sections: dict[str, Any] = {}
            for label, parent, attr in (
                ("general", setup, "general"),
                ("models", setup, "models"),
                ("materials", setup, "materials"),
                ("boundary_conditions", setup, "boundary_conditions"),
                ("cell_zone_conditions", setup, "cell_zone_conditions"),
                ("methods", solution, "methods"),
                ("controls", solution, "controls"),
            ):
                node = getattr(parent, attr, None) if parent is not None else None
                if node is not None:
                    sections[label] = _snap(node)
            return {"status": "ok", "sections": sections}

        try:
            return await self._run_thread(run)
        except Exception as exc:  # noqa: BLE001
            return error_envelope(
                error_code="baseline_failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
            )

    async def list_fields(self, *, scope: str = "any") -> dict[str, Any]:
        result = await super().list_fields(scope=scope)
        if result and result.get("fields"):
            annotated = dict(result)
            if "complete" not in annotated:
                annotated["complete"] = False
                annotated["completeness"] = "not-declared-by-upstream"
            if "truncated" not in annotated:
                annotated["truncated"] = None
            return annotated

        solver = getattr(self, "_solver", None)
        fields = getattr(solver, "fields", None)
        field_data = getattr(fields, "field_data", None)

        names: set[str] = set()
        errors: list[dict[str, str]] = []
        for attribute in ("scalar_fields", "vector_fields"):
            getter = getattr(field_data, attribute, None)
            if not callable(getter):
                errors.append(
                    {
                        "getter": attribute,
                        "error_code": "field_getter_unavailable",
                        "error_class": "probe",
                        "error": f"fields.field_data.{attribute} is unavailable",
                    }
                )
                continue
            try:
                values = getter() or []
                names.update(str(value) for value in values)
            except Exception as exc:
                errors.append(
                    {
                        "getter": attribute,
                        "error_code": "field_getter_failed",
                        "error_class": "probe",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        ordered = sorted(names)
        truncated = len(ordered) > 200
        return {
            "fields": ordered[:200],
            "total": len(ordered),
            "truncated": truncated,
            # complete marks that the returned set is the whole
            # enumeration: no getter errors and no payload cut.
            "complete": not errors and not truncated,
            "source": "fields.field_data",
            "scope": scope,
            "errors": errors,
        }

    async def settings_outline(
        self,
        *,
        paths: list[str],
        include_state: bool = False,
        include_print_state: bool = False,
        max_items: int = 200,
    ) -> dict[str, Any]:
        """Describe settings paths with active children/commands and metadata."""
        import io

        from ansys.fluent.core.solver.flobject import (
            Command,
            Group,
            ListObject,
            NamedObject,
            SettingsBase,
        )
        from ansys.fluent.mcp.solve.backends.introspection import resolve_path

        from .serialization import jsonable

        solver = self._require()
        root = solver.settings
        limit = max(1, min(int(max_items), 1000))

        def bounded(values: Any) -> tuple[list[Any], int]:
            items = list(values or [])
            return jsonable(items, max_items=limit), len(items)

        def describe(path: str) -> dict[str, Any]:
            node = resolve_path(root, path)
            if isinstance(node, NamedObject):
                kind = "named_object"
            elif isinstance(node, ListObject):
                kind = "list_object"
            elif isinstance(node, Group):
                kind = "group"
            elif isinstance(node, Command):
                kind = "command"
            elif isinstance(node, SettingsBase):
                kind = "primitive"
            else:
                kind = "unknown"
            entry: dict[str, Any] = {"path": path, "exists": True, "kind": kind}

            exposure = getattr(node, "exposure_level", None)
            entry["exposure_level"] = jsonable(exposure)

            child_names = getattr(node, "child_names", None)
            if callable(child_names):
                child_names = child_names()
            if child_names is None:
                getter = getattr(node, "get_object_names", None)
                if callable(getter):
                    child_names = getter()
            if child_names is not None:
                entry["child_names"], total = bounded(child_names)
                if total > len(entry["child_names"]):
                    entry["child_names_total"] = total
                    entry["child_names_truncated"] = True

            active_children = getattr(node, "get_active_child_names", None)
            if callable(active_children):
                try:
                    entry["active_child_names"], total = bounded(active_children())
                    if total > len(entry["active_child_names"]):
                        entry["active_child_names_total"] = total
                        entry["active_child_names_truncated"] = True
                except Exception as exc:  # noqa: BLE001 - per-path metadata
                    entry["active_child_names_error"] = f"{type(exc).__name__}: {exc}"

            command_names = getattr(node, "command_names", None)
            if callable(command_names):
                command_names = command_names()
            if command_names is not None:
                entry["command_names"], total = bounded(command_names)
                if total > len(entry["command_names"]):
                    entry["command_names_total"] = total
                    entry["command_names_truncated"] = True

            active_commands = getattr(node, "get_active_command_names", None)
            if callable(active_commands):
                try:
                    entry["active_command_names"], total = bounded(active_commands())
                    if total > len(entry["active_command_names"]):
                        entry["active_command_names_total"] = total
                        entry["active_command_names_truncated"] = True
                except Exception as exc:  # noqa: BLE001 - per-path metadata
                    entry["active_command_names_error"] = f"{type(exc).__name__}: {exc}"

            for name in ("is_active", "is_read_only", "default_value", "min", "max"):
                method = getattr(node, name, None)
                if callable(method):
                    try:
                        entry[name] = jsonable(method())
                    except Exception as exc:  # noqa: BLE001 - per-path metadata
                        entry[f"{name}_error"] = f"{type(exc).__name__}: {exc}"

            allowed = getattr(node, "allowed_values", None)
            if callable(allowed):
                try:
                    entry["allowed_values"] = jsonable(allowed(), max_items=limit)
                except Exception as exc:  # noqa: BLE001 - per-path metadata
                    entry["allowed_values_error"] = f"{type(exc).__name__}: {exc}"

            quantity = getattr(node, "as_quantity", None)
            if callable(quantity):
                try:
                    value = quantity()
                    entry["units"] = str(getattr(value, "units", value))
                except Exception as exc:  # noqa: BLE001 - per-path metadata
                    entry["units_error"] = f"{type(exc).__name__}: {exc}"

            if include_state:
                state = getattr(node, "state_with_units", None)
                if callable(state):
                    try:
                        entry["state_with_units"] = jsonable(state(), max_items=limit)
                    except Exception as exc:  # noqa: BLE001 - per-path metadata
                        entry["state_with_units_error"] = f"{type(exc).__name__}: {exc}"

            if include_print_state:
                printer = getattr(node, "print_state", None)
                if callable(printer):
                    buffer = io.StringIO()
                    try:
                        printer(out=buffer)
                        entry["print_state"] = buffer.getvalue()
                    except Exception as exc:  # noqa: BLE001 - per-path metadata
                        entry["print_state_error"] = f"{type(exc).__name__}: {exc}"
            return entry

        def run() -> dict[str, Any]:
            results: dict[str, Any] = {}
            resolved = 0
            for path in paths:
                try:
                    results[path] = describe(path)
                    resolved += 1
                except Exception as exc:  # noqa: BLE001 - isolate one bad path
                    results[path] = {
                        "path": path,
                        "exists": False,
                        "error_code": "path_probe_failed",
                        "error_class": "probe",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
            if not resolved:
                return error_envelope(
                    error_code="path_probe_failed",
                    message="no requested settings path resolved",
                    error_class="probe",
                    recovery=recovery_directive(
                        "retry",
                        retryable=True,
                        hint="check the path spelling and the live session",
                    ),
                    requested=len(paths),
                    resolved=resolved,
                    results=results,
                )
            return {
                "status": "ok",
                "requested": len(paths),
                "resolved": resolved,
                "results": results,
            }

        return await self._run_thread(run)

    async def set_exposure_level(self, *, level: str) -> dict[str, Any]:
        """Set the session-scoped settings exposure level."""
        from ansys.fluent.core import ExposureLevel

        from .serialization import jsonable

        try:
            parsed = ExposureLevel(str(level).strip().lower())
        except ValueError:
            return error_envelope(
                error_code="invalid_arguments",
                message="level must be one of stable, beta, alpha",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        solver = self._require()
        settings = solver.settings
        setter = getattr(settings, "set_exposure_level", None)
        if not callable(setter):
            return error_envelope(
                error_code="exposure_level_unsupported",
                message="settings.set_exposure_level is not available in this session",
                error_class="unavailable",
                recovery=recovery_directive("none"),
            )

        def apply() -> dict[str, Any]:
            previous = getattr(settings, "_global_exposure_level", None)
            setter(parsed)
            current = getattr(settings, "_global_exposure_level", None)
            return {
                "status": "ok",
                "previous": jsonable(previous),
                "current": jsonable(current),
                "session_only": True,
            }

        async with self._lifecycle.track("set_exposure_level") as finish:
            result = await self._run_thread(apply)
            finish(result)
            return result

    async def get_targeted_context(
        self,
        *,
        paths_to_check: list[str],
        named_object_types: list[str] | None = None,
        instance_state_fetch: list[str] | None = None,
    ) -> dict[str, Any]:
        async def one(path: str) -> dict[str, Any]:
            return await super(SettingsInspectionMixin, self).get_targeted_context(
                paths_to_check=[path],
                named_object_types=named_object_types,
                instance_state_fetch=instance_state_fetch,
            )

        if len(paths_to_check) <= 1:
            try:
                return await super().get_targeted_context(
                    paths_to_check=paths_to_check,
                    named_object_types=named_object_types,
                    instance_state_fetch=instance_state_fetch,
                )
            except Exception as exc:
                if not paths_to_check:
                    raise
                path = paths_to_check[0]
                return {
                    "active_status": {path: None},
                    "path_errors": {path: _path_probe_error(exc)},
                }

        merged: dict[str, Any] = {}
        path_errors: dict[str, dict[str, str]] = {}
        for path in paths_to_check:
            try:
                context = await one(path)
            except Exception as exc:
                merged.setdefault("active_status", {})[path] = None
                path_errors[path] = _path_probe_error(exc)
                continue
            for key, value in context.items():
                if isinstance(value, dict):
                    merged.setdefault(key, {}).update(value)
                elif key not in merged:
                    merged[key] = value
        if path_errors:
            merged["path_errors"] = path_errors
        return merged

    @staticmethod
    def _dynamic_settings_paths(code: str) -> list[str]:
        def render(node: ast.AST) -> str | None:
            if isinstance(node, ast.Name):
                return node.id
            if isinstance(node, ast.Attribute):
                base = render(node.value)
                return f"{base}.{node.attr}" if base else None
            if isinstance(node, ast.Subscript):
                base = render(node.value)
                if base and isinstance(node.slice, ast.Constant):
                    return f'{base}["{node.slice.value}"]'
            return None

        paths: set[str] = set()
        tree = ast.parse(code)
        for node in ast.walk(tree):
            candidate: ast.AST | None = None
            if isinstance(node, ast.Assign):
                candidate = node.targets[0]
            elif isinstance(node, ast.Call):
                candidate = node.func
            if candidate is None:
                continue
            rendered = render(candidate)
            matched_prefix = next(
                (p for p in ("solver.settings.", "session.settings.") if rendered and rendered.startswith(p)),
                None,
            )
            if not matched_prefix or '["' not in rendered:
                continue
            path = rendered[len(matched_prefix):]
            for suffix in (".set_state", ".get_state"):
                if path.endswith(suffix):
                    path = path[: -len(suffix)]
            paths.add(path)
        return sorted(paths)

    async def _validate_code_unwarned(self, code: str):
        result = await super().validate_code(code)
        if result.status != "error" or result.error_code != "unknown_settings_path":
            return result

        if re.search(r"\.(?:get_state|set_state)\b", code):
            class _StripStateOperations(ast.NodeTransformer):
                def visit_Call(self, node: ast.Call) -> ast.AST:
                    node = self.generic_visit(node)
                    if (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr in {"get_state", "set_state"}
                    ):
                        return node.func.value
                    return node

            try:
                normalized = ast.unparse(
                    ast.fix_missing_locations(
                        _StripStateOperations().visit(ast.parse(code))
                    )
                )
            except (SyntaxError, ValueError):
                return result
            normalized_result = await super().validate_code(normalized)
            if normalized_result.status == "ok":
                return normalized_result
            result = normalized_result

        try:
            paths = self._dynamic_settings_paths(code)
        except SyntaxError:
            return result
        if not paths or not self.is_connected():
            return result
        probes = await self.probe_path(paths)
        unresolved = [
            path
            for path in paths
            if not (
                probes.get(path, {}).get("exists")
                and probes[path].get("is_active")
            )
        ]
        value_parents = {
            path: path.removesuffix(".value")
            for path in unresolved
            if path.endswith(".value")
            and probes.get(path, {}).get("exists") is False
        }
        if value_parents:
            parent_probes = await self.probe_path(list(value_parents.values()))
            unresolved = [
                path
                for path in unresolved
                if path not in value_parents
                or not (
                    parent_probes.get(value_parents[path], {}).get("exists")
                    and parent_probes[value_parents[path]].get("is_active")
                )
            ]
        if unresolved:
            return result
        return validate_python_source(code, strict=True)

    def _live_version_key(self) -> str:
        solver = getattr(self, "_solver", None)
        if solver is None:
            return "unknown"
        try:
            value = str(solver.get_fluent_version())
        except Exception:
            return "unknown"
        match = re.search(r"(\d{2})\.(\d)", value)
        if match:
            return f"{match.group(1)}{match.group(2)}"
        release = re.search(r"\b20(\d{2})\s+R(\d)\b", value, flags=re.IGNORECASE)
        return f"{release.group(1)}{release.group(2)}" if release else "unknown"

    async def find_api(
        self,
        query: str,
        *,
        top_k: int = 10,
        kinds: list[str] | None = None,
        under: str | None = None,
    ) -> list[dict[str, Any]]:
        if self._catalog_disabled_after_memory_error:
            raise CatalogUnavailableError(
                "Catalog search is disabled after a memory failure; use live probes."
            )
        session_version = self._live_version_key()
        catalog_version = os.getenv("OMP_PYFLUENT_CATALOG_VERSION") or None
        custom_catalog = os.getenv("FLUIDS_MCP_API_OBJECTS_PATH", "").strip()
        exact_external_catalog = bool(
            custom_catalog
            and Path(custom_catalog).is_file()
            and catalog_version
            and catalog_version == session_version
        )
        enabled = os.getenv("OMP_PYFLUENT_ENABLE_MERGED_CATALOG", "").strip().lower()
        if not exact_external_catalog and enabled not in {"1", "true", "yes", "on"}:
            raise CatalogUnavailableError(
                "The merged offline catalog is unlabeled and disabled by default; "
                "use live probes, supply a matching versioned external catalog, or "
                "explicitly enable advisory catalog search."
            )
        try:
            hits = await super().find_api(query, top_k=min(top_k, 25), kinds=kinds, under=under)
        except MemoryError as exc:
            self._catalog_disabled_after_memory_error = True
            raise CatalogUnavailableError(
                "Catalog search exceeded memory and is disabled for this server; use live probes."
            ) from exc
        session_version = self._live_version_key()
        catalog_version = os.getenv("OMP_PYFLUENT_CATALOG_VERSION") or None
        policy = choose_catalog_policy(
            session_version=session_version,
            catalog_version=catalog_version,
        ).to_dict()
        return [{**hit, "grounding": policy} for hit in hits]

