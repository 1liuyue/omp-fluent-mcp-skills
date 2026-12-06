"""Lightweight solver output & receipt diagnostics (standard library only).

Extracts structured Fluent residual snapshots and known failure signatures from
bounded operation stdout/stderr so ``session_status`` notes and receipts expose
actionable error classes without forcing an LLM to parse raw logs by hand.
"""
from __future__ import annotations

import re
from typing import Any

_HEADER_RE = re.compile(r"^\s*iter\s+(?P<cols>.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_SCI_RE = re.compile(r"^[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?$")
_COUNTDOWN_RE = re.compile(r"^\d+:\d{2}:\d{2}$")

_REVERSED_FLOW_RE = re.compile(
    r"reversed\s+flow\s+in\s+(\d+)\s+faces?\s+on\s+([^\r\n.;]+)",
    re.IGNORECASE,
)
_CLIP_RE = re.compile(
    r"turbulent\s+viscosity\s+limited\s+to\s+viscosity\s+ratio\s+of\s+"
    r"([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s+in\s+(\d+)\s+cells?",
    re.IGNORECASE,
)
_AMG_DIV_RE = re.compile(r"divergence\s+detected\s+in\s+amg\s+solver(?:\s*:\s*([^\r\n]+))?", re.IGNORECASE)
_FPE_RE = re.compile(r"(?:floating\s+point\s+exception|error:\s*floating\s+point)", re.IGNORECASE)
_NEG_VOL_RE = re.compile(r"negative\s+cell\s+volume", re.IGNORECASE)
_PM_BOUNDARIES_RE = re.compile(r"pm/boundaries", re.IGNORECASE)
_UNBOUND_VAR_RE = re.compile(r"unbound\s+variable", re.IGNORECASE)
_LICENSE_RE = re.compile(
    r"(?:ansys\s+license\s+manager\s+error|failover\s+feature|"
    r"licensed\s+number\s+of\s+users\s+already\s+reached|no\s+such\s+feature\s+exists)",
    re.IGNORECASE,
)
_ORTHO_MIN_RE = re.compile(
    r"minimum\s+orthogonal\s+quality\s*[:=]\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
    re.IGNORECASE,
)
_ASPECT_MAX_RE = re.compile(
    r"maximum\s+aspect\s+ratio\s*[:=]\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
    re.IGNORECASE,
)
_SKEW_MAX_RE = re.compile(
    r"(?:maximum|max)\s+(?:cell\s+|face\s+)?skewness\s*[:=]\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
    re.IGNORECASE,
)
_MESH_TOPO_RE = re.compile(
    r"(left-handed\s+faces|free\s+faces|multi-connected|self-intersecting|(?:mesh\s+)?check\s+failed)",
    re.IGNORECASE,
)
_STAIR_STEP_RE = re.compile(r"stair-?stepping.*?(\d+)\s+locations?", re.IGNORECASE)
_BOI_LABELS_RE = re.compile(
    r"failed\s+to\s+update\s+task\s+[\"']Create Local Refinement Regions[\"'][^\r\n]*Labels",
    re.IGNORECASE,
)
_TASK_FAIL_RE = re.compile(r"failed\s+to\s+update\s+task\s+[\"']([^\"']+)[\"']", re.IGNORECASE)

# Severity order for surfacing one compact headline into operation.detail
_HEADLINE_PRIORITY = (
    "license_checkout_failed",
    "negative_cell_volume",
    "floating_point_exception",
    "divergence_amg",
    "invalid_mesh_topology",
    "meshing_boi_missing_labels",
    "meshing_task_failed",
    "low_orthogonal_quality",
    "high_skewness",
    "boundary_layer_stair_stepping",
    "v242_d1_pm_boundaries",
    "reversed_flow",
    "turbulence_clipping",
)


def _parse_residual_tail(text: str) -> tuple[int | None, list[str], dict[str, float]]:
    """Return ``(last_iteration, fields, last_residuals)`` from Fluent table text."""
    lines = text.splitlines()
    active_fields: list[str] = []
    last_iter: int | None = None
    last_residuals: dict[str, float] = {}

    for line in lines:
        header = _HEADER_RE.match(line)
        if header:
            raw_cols = header.group("cols").split()
            cleaned: list[str] = []
            for token in raw_cols:
                lower = token.lower()
                if lower in {"time/iter", "time", "iter"}:
                    break
                cleaned.append(token)
            if cleaned:
                active_fields = cleaned
            continue
        if not active_fields:
            continue
        parts = line.split()
        if len(parts) < 1 + len(active_fields):
            continue
        if not parts[0].isdigit():
            continue
        numeric_tokens = parts[1 : 1 + len(active_fields)]
        if not all(_SCI_RE.match(tok) for tok in numeric_tokens):
            continue
        # Reject lines where trailing token looks unrelated and there aren't enough floats
        try:
            values = [float(tok) for tok in numeric_tokens]
        except ValueError:
            continue
        last_iter = int(parts[0])
        last_residuals = dict(zip(active_fields, values))

    return last_iter, active_fields, last_residuals


def parse_solver_output(text: str) -> dict[str, Any]:
    """Extract residual tail and structured failure signatures from solver text."""
    if not text:
        return {
            "last_iteration": None,
            "residual_fields": [],
            "last_residuals": {},
            "mesh_quality_summary": {},
            "signatures": [],
            "headline": "",
        }

    last_iter, fields, last_residuals = _parse_residual_tail(text)
    signatures: list[dict[str, Any]] = []

    amg_matches = _AMG_DIV_RE.findall(text)
    if amg_matches:
        vars_seen = sorted({m.strip() for m in amg_matches if m.strip()})
        signatures.append(
            {
                "code": "divergence_amg",
                "count": len(amg_matches),
                "entities": vars_seen,
                "recovery_ref": "recovery.md#divergence-or-non-finite-field",
            }
        )

    fpe_matches = _FPE_RE.findall(text)
    if fpe_matches:
        signatures.append(
            {
                "code": "floating_point_exception",
                "count": len(fpe_matches),
                "entities": [],
                "recovery_ref": "recovery.md#divergence-or-non-finite-field",
            }
        )

    neg_matches = _NEG_VOL_RE.findall(text)
    if neg_matches:
        signatures.append(
            {
                "code": "negative_cell_volume",
                "count": len(neg_matches),
                "entities": [],
                "recovery_ref": "recovery.md#invalid-mesh-or-topology",
            }
        )

    if _PM_BOUNDARIES_RE.search(text) and _UNBOUND_VAR_RE.search(text):
        signatures.append(
            {
                "code": "v242_d1_pm_boundaries",
                "count": len(_PM_BOUNDARIES_RE.findall(text)),
                "entities": ["pm/boundaries"],
                "hint": (
                    "Triggered by passing inactive physics= to results.report.fluxes.*; "
                    "omit physics= (and inactive domain=) or use compute_boundary_flux."
                ),
                "recovery_ref": "gates.md#conservation-surface-integral-fallback",
            }
        )

    lic_matches = _LICENSE_RE.findall(text)
    if lic_matches:
        signatures.append(
            {
                "code": "license_checkout_failed",
                "count": len(lic_matches),
                "entities": [],
                "recovery_ref": "references/license-recovery.md",
            }
        )

    rev_matches = _REVERSED_FLOW_RE.findall(text)
    if rev_matches:
        zones = sorted({zone.strip() for _, zone in rev_matches if zone.strip()})
        max_faces = max(int(faces) for faces, _ in rev_matches)
        signatures.append(
            {
                "code": "reversed_flow",
                "count": len(rev_matches),
                "max_faces": max_faces,
                "entities": zones,
                "recovery_ref": "recovery.md#steady-convergence-stall",
            }
        )

    clip_matches = _CLIP_RE.findall(text)
    if clip_matches:
        max_cells = max(int(cells) for _, cells in clip_matches)
        signatures.append(
            {
                "code": "turbulence_clipping",
                "count": len(clip_matches),
                "max_cells": max_cells,
                "entities": [],
                "recovery_ref": "recovery.md#excessive-clipping-or-limits",
            }
        )

    mesh_quality_summary: dict[str, float] = {}
    ortho_matches = _ORTHO_MIN_RE.findall(text)
    if ortho_matches:
        ortho_val = float(ortho_matches[-1])
        mesh_quality_summary["orthogonal_quality_min"] = ortho_val
        if ortho_val < 0.01:
            signatures.append(
                {
                    "code": "low_orthogonal_quality",
                    "value": ortho_val,
                    "threshold": 0.01,
                    "entities": [],
                    "recovery_ref": "recovery.md#invalid-mesh-or-topology",
                }
            )
    aspect_matches = _ASPECT_MAX_RE.findall(text)
    if aspect_matches:
        mesh_quality_summary["aspect_ratio_max"] = float(aspect_matches[-1])
    skew_matches = _SKEW_MAX_RE.findall(text)
    if skew_matches:
        skew_val = float(skew_matches[-1])
        mesh_quality_summary["skewness_max"] = skew_val
        if skew_val > 0.95:
            signatures.append(
                {
                    "code": "high_skewness",
                    "value": skew_val,
                    "threshold": 0.95,
                    "entities": [],
                    "recovery_ref": "recovery.md#invalid-mesh-or-topology",
                }
            )
    topo_matches = _MESH_TOPO_RE.findall(text)
    if topo_matches:
        markers = sorted({m.strip().lower() for m in topo_matches if m.strip()})
        signatures.append(
            {
                "code": "invalid_mesh_topology",
                "count": len(topo_matches),
                "entities": markers,
                "recovery_ref": "recovery.md#invalid-mesh-or-topology",
            }
        )
    boi_labels_matches = _BOI_LABELS_RE.findall(text)
    if boi_labels_matches:
        signatures.append(
            {
                "code": "meshing_boi_missing_labels",
                "count": len(boi_labels_matches),
                "entities": ["Create Local Refinement Regions"],
                "hint": (
                    "Use CreationMethod='Box' and "
                    "BoundingBoxObject.SizeRelativeLength='Directly specify coordinates', "
                    "and create each child via AddChildAndUpdate()."
                ),
                "recovery_ref": "recovery.md#meshing-workflow-and-boundary-layer",
            }
        )
    else:
        task_fails = _TASK_FAIL_RE.findall(text)
        if task_fails:
            signatures.append(
                {
                    "code": "meshing_task_failed",
                    "count": len(task_fails),
                    "entities": sorted({t.strip() for t in task_fails if t.strip()}),
                    "recovery_ref": "recovery.md#meshing-workflow-and-boundary-layer",
                }
            )
    stair_matches = _STAIR_STEP_RE.findall(text)
    if stair_matches:
        max_loc = max(int(n) for n in stair_matches)
        mesh_quality_summary["stair_step_locations"] = float(max_loc)
        if max_loc > 0:
            signatures.append(
                {
                    "code": "boundary_layer_stair_stepping",
                    "count": len(stair_matches),
                    "max_locations": max_loc,
                    "entities": [],
                    "recovery_ref": "recovery.md#meshing-workflow-and-boundary-layer",
                }
            )

    by_code = {item["code"]: item for item in signatures}
    headline = ""
    for code in _HEADLINE_PRIORITY:
        if code in by_code:
            item = by_code[code]
            suffix = ""
            if item.get("entities"):
                suffix = f"({','.join(item['entities'][:2])})"
            elif "max_cells" in item:
                suffix = f"(max_cells={item['max_cells']})"
            elif "value" in item:
                suffix = f"(value={item['value']})"
            headline = f"diag={code}{suffix}"[:160]
            break

    return {
        "last_iteration": last_iter,
        "residual_fields": fields,
        "last_residuals": last_residuals,
        "mesh_quality_summary": mesh_quality_summary,
        "signatures": signatures,
        "headline": headline,
    }


__all__ = ["parse_solver_output"]
