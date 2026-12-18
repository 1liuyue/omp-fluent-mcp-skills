"""Probe Fluent settings paths before writing them.

PyFluent settings objects raise AttributeError deep inside a call chain when a
path segment does not exist (for example a wrong workflow key such as
``ImportCadPreferences``).  This helper resolves the full path first, checks
the allowed values when the object exposes them, and only then writes.
"""
from __future__ import annotations

from typing import Any


class SettingPathError(ValueError):
    """A settings path is missing or a requested value is not allowed."""


def _children(node: Any) -> list[str]:
    names = getattr(node, "child_names", None)
    if callable(names):
        try:
            names = names()
        except Exception:
            names = None
    if isinstance(names, (list, tuple)):
        return [str(name) for name in names]
    return []


def resolve_setting(root: Any, dotted: str) -> Any:
    if not dotted or not isinstance(dotted, str):
        raise SettingPathError("settings path must be a non-empty dotted string")
    node = root
    traversed: list[str] = []
    for part in dotted.split("."):
        if not hasattr(node, part):
            available = _children(node)
            hint = f"; available children: {available[:12]}" if available else ""
            raise SettingPathError(
                f"Fluent setting path not found: {dotted} "
                f"(missing {part!r} after {'.'.join(traversed) or '<root>'}{hint})"
            )
        node = getattr(node, part)
        traversed.append(part)
    return node


def allowed_values(node: Any) -> list[Any] | None:
    getter = getattr(node, "allowed_values", None)
    if callable(getter):
        try:
            values = getter()
        except Exception:
            return None
        if isinstance(values, (list, tuple, set)):
            return list(values)
    return None


def set_setting_checked(root: Any, dotted: str, value: Any) -> Any:
    """Resolve ``dotted``, validate allowed values if available, then ``set_state``."""
    node = resolve_setting(root, dotted)
    allowed = allowed_values(node)
    if allowed is not None and value not in allowed:
        raise SettingPathError(
            f"value {value!r} is not allowed for {dotted}; allowed: {allowed[:20]}"
        )
    setter = getattr(node, "set_state", None)
    if not callable(setter):
        raise SettingPathError(f"setting path {dotted} has no set_state()")
    setter(value)
    return node


__all__ = ["SettingPathError", "resolve_setting", "allowed_values", "set_setting_checked"]
