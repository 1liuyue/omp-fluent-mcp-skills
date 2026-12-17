"""Cross-check stated post-processing references against case read-back.

A mismatch is a finding. An analysis script value may be used only after it
reproduces a number already present in a tool receipt.
"""
from __future__ import annotations

import math
from typing import Any

# stated key -> read-back keys accepted as the same quantity
_ALIASES = {
    "velocity": ("velocity", "velocity_m_s", "U_inf", "Uinf"),
    "area": ("area", "area_m2", "reference_area"),
    "density": ("density", "rho", "rho_kg_m3"),
    "direction": ("direction", "lift_direction", "drag_direction"),
}


def _pick(payload: dict[str, Any], names: tuple[str, ...]) -> Any:
    for name in names:
        if name in payload:
            return payload[name]
    return None


def _close(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-12)


def crosscheck_references(stated: dict[str, Any], readback: dict[str, Any]) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    for key, names in _ALIASES.items():
        left = _pick(stated, names)
        right = _pick(readback, names)
        if left is None or right is None:
            continue
        if key == "direction":
            if not _direction_close(left, right):
                findings.append(_finding(key, left, right, "方向向量与 case 读回值不一致"))
            continue
        if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
            findings.append(_finding(key, left, right, f"{key} 不是可比较的有限数"))
            continue
        if not math.isfinite(float(left)) or not math.isfinite(float(right)) or not _close(float(left), float(right)):
            findings.append(_finding(key, left, right, f"{key} 与 case 读回值不一致"))
    return {"schema_version": 1, "findings": findings}


def reproduce_receipt(script_value: float, receipt_value: float, *, units: str) -> dict[str, Any]:
    if not str(units).strip():
        raise ValueError("units are required to reproduce a receipt value")
    if not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in (script_value, receipt_value)):
        matched = False
    else:
        matched = _close(float(script_value), float(receipt_value))
    finding = None
    if not matched:
        finding = {
            "id": "script-does-not-reproduce-receipt",
            "severity": "blocker",
            "claim": "分析脚本没有复现工具回执中的数值，结果不能使用",
            "action_required": "先改正脚本直到与回执一致，再采用脚本输出",
            "evidence_path": "receipt",
            "script_value": script_value,
            "receipt_value": receipt_value,
            "units": units,
        }
    return {"matched": matched, "units": units, "finding": finding}


def _direction_close(left: Any, right: Any) -> bool:
    if not isinstance(left, (list, tuple)) or not isinstance(right, (list, tuple)):
        return False
    if len(left) != len(right) or not left:
        return False
    try:
        a = [float(v) for v in left]
        b = [float(v) for v in right]
    except (TypeError, ValueError):
        return False
    if any(not math.isfinite(v) for v in a + b):
        return False
    na = math.sqrt(sum(v * v for v in a))
    nb = math.sqrt(sum(v * v for v in b))
    if na == 0.0 or nb == 0.0:
        return False
    dot = sum(x * y for x, y in zip(a, b)) / (na * nb)
    return abs(dot - 1.0) <= 1e-9


def _finding(key: str, stated: Any, readback: Any, claim: str) -> dict[str, Any]:
    return {
        "id": f"reference-{key}",
        "severity": "major",
        "variable": key,
        "stated": stated,
        "readback": readback,
        "claim": claim,
        "action_required": "核对用户给出的参考量和 case 读回值；不一致时不要采用该后处理结果",
        "evidence_path": "derived/reference_crosscheck.json",
    }
