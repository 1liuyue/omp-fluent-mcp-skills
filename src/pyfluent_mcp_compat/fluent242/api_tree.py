"""Measured solver settings. Generated classes alone never authorize writes."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from omp_platform.ir import NativeSettingOp
from omp_platform.security import atomic_write_json, resolve_confined_path


class ApiNode(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    node_type: str
    read_only: bool
    allowed_values: list[bool | int | float | str] | None = None
    min_value: int | float | None = None
    max_value: int | float | None = None


class ApiTreeV2(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", revalidate_instances="always")
    schema_version: Literal[2] = 2
    host_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    product_version: Literal["24.2.0"] = "24.2.0"
    service_pack: int = Field(ge=0)
    nodes: dict[str, ApiNode]
    _file: Path | None = PrivateAttr(default=None)
    _digest: str | None = PrivateAttr(default=None)
    _lock_digest: str | None = PrivateAttr(default=None)


_TYPES = {
    "boolean": bool, "bool": bool, "integer": int, "int": int,
    "real": float, "float": float, "string": str, "str": str,
}


def _attribute(node, name, default=None):
    value = getattr(node, name, default)
    return value() if callable(value) else value


def _collect(group, prefix, nodes, parent_readonly=False):
    # Only visit active, named Settings children. Never invoke commands or queries.
    names = _attribute(group, "get_active_child_names")
    if names is None:
        names = group.child_names
    for name in names:
        if not name.isidentifier() or name.startswith("_"):
            continue
        node = getattr(group, name)
        path = prefix + name
        if hasattr(node, "child_names"):
            _collect(node, path + ".", nodes, parent_readonly or _attribute(node, "is_read_only", False))
            continue
        kind = getattr(node, "node_type", None)
        if kind is None:
            kind = next((base.__name__.lower() for base in type(node).__mro__
                         if base.__name__.lower().removesuffix("list") in _TYPES), "unknown")
        allowed = _attribute(node, "allowed_values")
        nodes[path] = ApiNode(
            node_type=kind.lower(),
            read_only=parent_readonly or _attribute(node, "is_read_only", getattr(node, "read_only", True)),
            allowed_values=[allowed] if isinstance(allowed, str) else allowed,
            min_value=_attribute(node, "min", getattr(node, "min_value", None)),
            max_value=_attribute(node, "max", getattr(node, "max_value", None)),
        )


def introspect_api_tree_v2(solver, *, host_fingerprint: str, product_version: str = "24.2.0",
                           service_pack: int = 0) -> ApiTreeV2:
    nodes = {}
    if solver is not None:
        _collect(solver.settings, "", nodes)
    return ApiTreeV2(host_fingerprint=host_fingerprint, product_version=product_version,
                     service_pack=service_pack, nodes=nodes)


def _tree_path(path):
    path = Path(path).absolute()
    return resolve_confined_path(path, [path.parent])


def save_api_tree_v2(path: str | Path, api_tree: ApiTreeV2) -> Path:
    return atomic_write_json(_tree_path(path), api_tree.model_dump())


def load_api_tree_v2(path: str | Path) -> ApiTreeV2:
    """Bind to the exact bytes observed, including the bundle lock when present."""
    path = _tree_path(path)
    raw = path.read_bytes()
    tree = ApiTreeV2.model_validate_json(raw)
    tree._file = path
    tree._digest = hashlib.sha256(raw).hexdigest()
    lock = _tree_path(path.with_name("profile-lock.json"))
    if lock.exists() or path.parent.name == tree.host_fingerprint:
        lock_bytes = lock.read_bytes()
        tree._lock_digest = hashlib.sha256(lock_bytes).hexdigest()
        profile = json.loads(lock_bytes)
        if (not isinstance(profile, dict) or not isinstance(profile.get("digests"), dict)
                or not isinstance(profile.get("source"), dict)
                or profile["digests"].get("api_tree_sha256") != tree._digest
                or profile.get("host_fingerprint") != tree.host_fingerprint
                or profile["source"]["service_pack"] != tree.service_pack
                or profile["source"]["product_version"] != tree.product_version):
            raise ValueError("api_tree_profile_mismatch")
    return tree


def _valid(node: ApiNode, value) -> bool:
    kind = node.node_type
    many = kind.endswith("list")
    if many != isinstance(value, list):
        return False
    expected = _TYPES.get(kind.removesuffix("list").rstrip("_"))
    if expected is None:
        return False
    for item in value if many else [value]:
        if type(item) is not expected and not (expected is float and type(item) is int):
            return False
        if type(item) is float and not math.isfinite(item):
            return False
        if node.allowed_values is not None and not any(
            type(item) is type(option) and item == option for option in node.allowed_values
        ):
            return False
        if node.min_value is not None or node.max_value is not None:
            if (expected not in (int, float) or (node.min_value is not None and item < node.min_value)
                    or (node.max_value is not None and item > node.max_value)):
                return False
    return True


def current_tree(api_tree: ApiTreeV2 | Path | str | None) -> ApiTreeV2:
    try:
        if isinstance(api_tree, (str, Path)):
            api_tree = load_api_tree_v2(api_tree)
        elif isinstance(api_tree, ApiTreeV2) and api_tree._file is not None:
            latest = load_api_tree_v2(api_tree._file)
            if latest._digest != api_tree._digest or latest._lock_digest != api_tree._lock_digest:
                raise ValueError("api_tree_changed")
            api_tree = latest
        if not isinstance(api_tree, ApiTreeV2) or not api_tree.nodes:
            raise ValueError("empty_api_tree")
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise ValueError("api_tree_required_for_tier2") from exc
    return api_tree


def validate_tier2_against_api_tree(ops, api_tree) -> list[NativeSettingOp]:
    return validate_ops(ops, current_tree(api_tree))


def validate_ops(ops, tree: ApiTreeV2) -> list[NativeSettingOp]:
    result = []
    seen = set()
    for raw in ops:
        try:
            op = NativeSettingOp.model_validate(raw, strict=True)
        except ValueError as exc:
            raise ValueError("invalid_tier2_value") from exc
        node = tree.nodes.get(op.path)
        if node is None:
            raise ValueError(f"unknown_tier2_api_path: {op.path}")
        if node.read_only:
            raise ValueError(f"readonly_tier2_api_path: {op.path}")
        if op.path in seen or not _valid(node, op.value):
            raise ValueError(f"invalid_tier2_value: {op.path}")
        seen.add(op.path)
        result.append(op)
    return result
