"""Mesh-series evidence for drag, separation and heat-load claims.

A quantitative claim of those kinds cannot support Delivery unless a series
records at least two meshes, keeps physics and numerics fixed, varies the
mesh, and stores a finite change for every claimed metric. This module does
not judge whether the change is small enough.
"""
from __future__ import annotations

import math
from typing import Any

QUANTITATIVE_KINDS = frozenset({"drag", "separation", "heat_load"})


def quantitative_claims(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        return []
    claims = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        if item.get("kind") not in QUANTITATIVE_KINDS:
            continue
        metric = item.get("metric_id")
        if not isinstance(metric, str) or not metric.strip():
            continue
        claims.append({"kind": item["kind"], "metric_id": metric})
    return claims


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def grid_series_gaps(claims: list[dict[str, Any]], series: Any) -> list[str]:
    """Return human-readable gaps. An empty claim list has nothing to prove."""
    if not claims:
        return []
    if not isinstance(series, dict):
        return ["derived/grid_series.json is missing"]
    gaps: list[str] = []
    meshes = series.get("meshes")
    if not isinstance(meshes, list) or len([item for item in meshes if isinstance(item, dict)]) < 2:
        gaps.append("mesh series needs at least two meshes")
    fixed = series.get("fixed") if isinstance(series.get("fixed"), list) else []
    if "physics" not in fixed or "numerics" not in fixed:
        gaps.append("physics and numerics must stay fixed")
    varied = series.get("varied") if isinstance(series.get("varied"), list) else []
    if "mesh" not in varied:
        gaps.append("mesh density must be the varied factor")
    targets = {
        item.get("metric_id"): item
        for item in (series.get("targets") or [])
        if isinstance(item, dict)
    }
    for claim in claims:
        target = targets.get(claim["metric_id"])
        change = target.get("change") if isinstance(target, dict) else None
        if not _finite(change):
            gaps.append(f"target change for {claim['metric_id']} is not recorded")
    return gaps
