"""Deterministic figure caption & annotation QC gate (Module C3).

Implements 9 mechanical checks (QC-1 through QC-9) aligned with
``docs/operations/caption-spec.md`` and ``AGENTS.md``. Passing mechanical QC
supports ``EVIDENCE-COMPLETE`` only and never substitutes for human visual PASS.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

FILENAME_LEAK_RE = re.compile(
    r"(\.(?:cas|dat|msh|jou)(?:\.h5)?\b|[A-Za-z]:\\|/(?:home|Users)/)", re.IGNORECASE
)
PANEL_RE = re.compile(r"\(([a-z])\)")
PRESSURE_RE = re.compile(r"\b(pressure|static pressure|total pressure)\b|静压|总压|压力", re.IGNORECASE)
PRESSURE_REF_RE = re.compile(r"\b(gauge|absolute|reference|p_ref|p_inf|p_0)\b|表压|绝压|参考压", re.IGNORECASE)
STEADY_RE = re.compile(r"\bsteady\b|稳态", re.IGNORECASE)
TRAJECTORY_RE = re.compile(r"\b(particle\s+trajector|transient\s+trajector|pathline)\w*\b|瞬态迹线|粒子轨迹", re.IGNORECASE)
UNIT_RE = re.compile(
    r"(\b(m/s|m\s*s\^-1|Pa|kPa|MPa|K|°C|mm|cm|m|s\^-1|s\^-2|kg/s|kg/m3|kg/m\^3|N|W|DPI)\b|\[[^\]]+\]|\([-A-Za-z0-9/^·\s]+\)|无量纲|dimensionless)",
    re.IGNORECASE,
)
KIND_REQUIRED = {
    "mesh": ("case_label", "section", "topology", "renderer", "dpi", "panels"),
    "contour": ("case_label", "variable", "units", "selection", "association", "time_set", "display_range", "cmap", "renderer", "dpi"),
    "vector_streamline": ("case_label", "variable", "units", "selection", "time_set", "renderer", "dpi"),
    "xy": ("case_label", "x_label", "x_units", "y_label", "y_units", "series_sources", "renderer", "dpi"),
}
BRACKET_UNIT_RE = re.compile(r"\[\s*(?:m/s|m\s*s\^-1|Pa|kPa|MPa|K|°C|mm|cm|m|s\^-1|s\^-2|kg/s|kg/m3|kg/m\^3|N|W|DPI)\s*\]", re.IGNORECASE)
PAREN_UNIT_RE = re.compile(r"\(\s*(?:m/s|m\s*s\^-1|Pa|kPa|MPa|K|°C|mm|cm|m|s\^-1|s\^-2|kg/s|kg/m3|kg/m\^3|N|W|DPI)\s*\)", re.IGNORECASE)
SUBJECTIVE_PATTERNS = [
    re.compile(r"高度一致|完美吻合|完全一致|证明已收敛|显然正确|肉眼可见收敛"),
    re.compile(r"\b(perfect agreement|excellent agreement|proves convergence|obviously converged)\b", re.IGNORECASE),
]


def _check_single_caption(item: dict[str, Any], receipt_item: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    scene = str(item.get("scene") or "unknown")
    en = str(item.get("caption_en") or "")
    zh = str(item.get("caption_zh") or "")
    combined = f"{en}\n{zh}"
    suptitle = str(item.get("in_figure_suptitle") or "")

    meta = item.get("caption_meta") or {}
    kind = str(item.get("kind") or meta.get("kind") or "")
    missing = [key for key in KIND_REQUIRED.get(kind, ()) if (meta.get(key) or item.get(key)) in (None, "", [])]
    if missing:
        failures.append(
            {
                "rule": "QC-8",
                "scene": scene,
                "field": "caption_meta",
                "message": f"Missing required {kind} caption metadata: {missing}",
            }
        )
    if item.get("publication_mode") and suptitle:
        failures.append(
            {
                "rule": "QC-9",
                "scene": scene,
                "field": "in_figure_suptitle",
                "message": "Publication mode forbids an in-figure suptitle",
            }
        )

    # QC-1: filename / path leakage
    for field_name, text in (("caption_en", en), ("caption_zh", zh), ("in_figure_suptitle", suptitle)):
        if text and FILENAME_LEAK_RE.search(text):
            failures.append(
                {
                    "rule": "QC-1",
                    "scene": scene,
                    "field": field_name,
                    "message": f"Raw solver filename or local path leaked in {field_name}",
                }
            )

    # QC-2: panel label consistency
    expected_panels = [str(p).strip() for p in (item.get("panels") or []) if str(p).strip()]
    if expected_panels:
        expected_letters = [m.group(1) for p in expected_panels if (m := PANEL_RE.search(p))]
        for lang, text in (("caption_en", en), ("caption_zh", zh)):
            if not text:
                continue
            found_letters = PANEL_RE.findall(text)
            if sorted(set(expected_letters)) != sorted(set(found_letters)):
                failures.append(
                    {
                        "rule": "QC-2",
                        "scene": scene,
                        "field": lang,
                        "message": f"Panel labels mismatch in {lang}: expected {expected_letters}, found {found_letters}",
                    }
                )

    # QC-3 (per-item part): physical unit presence
    if combined.strip() and not UNIT_RE.search(combined):
        failures.append(
            {
                "rule": "QC-3",
                "scene": scene,
                "field": "caption",
                "message": "No physical unit or explicit dimensionless marker found in caption",
            }
        )

    # QC-4: pressure reference & steady streamline terminology
    if PRESSURE_RE.search(combined) and not PRESSURE_REF_RE.search(combined):
        failures.append(
            {
                "rule": "QC-4",
                "scene": scene,
                "field": "caption",
                "message": "Pressure field mentioned without gauge/absolute or reference pressure specification",
            }
        )
    if STEADY_RE.search(combined) and TRAJECTORY_RE.search(combined):
        failures.append(
            {
                "rule": "QC-4",
                "scene": scene,
                "field": "caption",
                "message": "Steady-state flow must not describe streamlines as transient/particle trajectories",
            }
        )

    # QC-6: renderer attribution consistency
    declared_renderer = str(item.get("renderer") or "")
    receipt_renderer = str((receipt_item or {}).get("renderer") or "")
    if receipt_renderer and declared_renderer and declared_renderer != receipt_renderer:
        failures.append(
            {
                "rule": "QC-6",
                "scene": scene,
                "field": "renderer",
                "message": f"Renderer mismatch: caption metadata={declared_renderer!r}, receipt={receipt_renderer!r}",
            }
        )
    if (receipt_renderer.startswith("host-") or declared_renderer.startswith("host-")) and re.search(
        r"\bsolver-native\b|求解器原生截图", combined, re.IGNORECASE
    ):
        failures.append(
            {
                "rule": "QC-6",
                "scene": scene,
                "field": "caption",
                "message": "Host-rendered figure mislabeled as solver-native in caption",
            }
        )

    # QC-7: subjective / overclaiming language
    for pat in SUBJECTIVE_PATTERNS:
        m = pat.search(combined)
        if m:
            warnings.append(
                {
                    "rule": "QC-7",
                    "scene": scene,
                    "match": m.group(0),
                    "message": f"Unquantified subjective claim detected: {m.group(0)!r}",
                }
            )

    return failures, warnings


def audit_captions(
    bundle: dict[str, Any],
    receipt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    captions = list(bundle.get("captions") or [])
    rec_map = {
        str(r["scene"]): r
        for r in ((receipt or {}).get("receipts") or [])
        if isinstance(r, dict) and r.get("scene")
    }
    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    unit_styles: set[str] = set()
    groups: dict[str, list[dict[str, Any]]] = {}

    for item in captions:
        if item.get("unit_style"):
            unit_styles.add(str(item["unit_style"]))
        if not item.get("unit_style"):
            caption_text = str(item.get("caption_en") or "")
            if BRACKET_UNIT_RE.search(caption_text):
                unit_styles.add("bracket")
            if PAREN_UNIT_RE.search(caption_text):
                unit_styles.add("paren")
        if item.get("comparison_group"):
            groups.setdefault(str(item["comparison_group"]), []).append(item)
        f, w = _check_single_caption(item, rec_map.get(str(item.get("scene") or "")))
        failures.extend(f)
        warnings.extend(w)

    # QC-3 (batch-level): consistent unit bracket style across batch
    if len(unit_styles) > 1:
        failures.append(
            {
                "rule": "QC-3",
                "scene": "<batch>",
                "field": "unit_style",
                "message": f"Mixed unit bracket styles in one batch: {sorted(unit_styles)}",
            }
        )

    # QC-5: shared display_range across comparison_group
    for grp, members in groups.items():
        ranges = [tuple(m["display_range"]) if m.get("display_range") else None for m in members]
        if any(r is None for r in ranges) or len(set(ranges)) > 1:
            failures.append(
                {
                    "rule": "QC-5",
                    "scene": f"group:{grp}",
                    "field": "display_range",
                    "message": f"Comparison group {grp!r} does not share an identical frozen display_range: {ranges}",
                }
            )
        for m in members:
            text = f"{m.get('caption_en', '')}\n{m.get('caption_zh', '')}"
            if not re.search(r"shared\s+color\s+scale|共享色标", text, re.IGNORECASE):
                failures.append(
                    {
                        "rule": "QC-5",
                        "scene": str(m.get("scene") or grp),
                        "field": "caption",
                        "message": f"Figure in comparison_group {grp!r} must explicitly state shared color scale in caption",
                    }
                )

    status = "FAIL" if failures else ("WARN" if warnings else "EVIDENCE-COMPLETE")
    return {
        "schema_version": 1,
        "tool": "caption_qc.py",
        "status": status,
        "figures_checked": len(captions),
        "fail_count": len(failures),
        "warn_count": len(warnings),
        "failures": failures,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run deterministic QC checks (QC-1..QC-9) on figure captions.")
    parser.add_argument("--captions", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, default=None)
    args = parser.parse_args()

    bundle = json.loads(args.captions.read_text(encoding="utf-8"))
    receipt = json.loads(args.receipt.read_text(encoding="utf-8")) if args.receipt else None
    report = audit_captions(bundle, receipt)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["fail_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
