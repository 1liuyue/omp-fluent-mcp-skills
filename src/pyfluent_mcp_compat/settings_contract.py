"""Recorded PyFluent Settings API schema contract validator for offline drift detection."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RecordedSettingsNode:
    """Captured metadata for one PyFluent settings tree node."""

    path: str
    value_type: str  # "bool" | "float" | "int" | "str" | "list" | "dict" | "choice"
    allowed_values: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecordedSettingsSchema:
    """Host-recorded PyFluent settings tree contract used to catch offline mock/API drift."""

    product_version: str
    service_pack: int
    pyfluent_version: str
    nodes: dict[str, RecordedSettingsNode] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "RecordedSettingsSchema":
        if not isinstance(payload, dict):
            raise ValueError("schema payload must be a dict")
        raw_nodes = payload.get("nodes")
        if not isinstance(raw_nodes, dict):
            raise ValueError("schema payload requires a 'nodes' mapping")
        nodes: dict[str, RecordedSettingsNode] = {}
        for path, meta in raw_nodes.items():
            if not isinstance(meta, dict) or not isinstance(meta.get("value_type"), str):
                raise ValueError(f"invalid schema node metadata: {path}")
            allowed = tuple(str(x) for x in meta.get("allowed_values", ()))
            nodes[str(path)] = RecordedSettingsNode(
                path=str(path),
                value_type=meta["value_type"],
                allowed_values=allowed,
            )
        return cls(
            product_version=str(payload.get("product_version", "unknown")),
            service_pack=int(payload.get("service_pack", 0)),
            pyfluent_version=str(payload.get("pyfluent_version", "unknown")),
            nodes=nodes,
        )

    @classmethod
    def from_file(cls, path: str | Path) -> "RecordedSettingsSchema":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def validate_write(self, path: str, value: Any) -> None:
        """Fail-closed check that `path` exists in the recorded Fluent schema and accepts `value`."""
        node = self.nodes.get(path)
        if node is None:
            raise ValueError(f"settings_schema_unknown_path:{path}")
        vt = node.value_type
        if vt == "choice":
            if not isinstance(value, str) or (node.allowed_values and value not in node.allowed_values):
                raise ValueError(
                    f"settings_schema_invalid_choice:{path}:value={value!r}:allowed={list(node.allowed_values)}"
                )
        elif vt == "bool":
            if not isinstance(value, bool):
                raise ValueError(f"settings_schema_type_mismatch:{path}:expected=bool:got={type(value).__name__}")
        elif vt == "int":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"settings_schema_type_mismatch:{path}:expected=int:got={type(value).__name__}")
        elif vt == "float":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"settings_schema_type_mismatch:{path}:expected=float:got={type(value).__name__}")
        elif vt == "str":
            if not isinstance(value, str):
                raise ValueError(f"settings_schema_type_mismatch:{path}:expected=str:got={type(value).__name__}")
        elif vt == "list":
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"settings_schema_type_mismatch:{path}:expected=list:got={type(value).__name__}")
        elif vt == "dict":
            if not isinstance(value, dict):
                raise ValueError(f"settings_schema_type_mismatch:{path}:expected=dict:got={type(value).__name__}")
        else:
            raise ValueError(f"settings_schema_unsupported_type:{path}:{vt}")
