"""Publication-grade bilingual CFD figure caption builder (Module C2).

Reads ``manifest.json`` + ``render-receipt.json`` (and optional operator JSON) to
generate structured ``captions.json`` and human-ready ``captions.md`` (English,
Chinese, and LaTeX ``\\caption{...}``) without manual number transcription.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


def _scene_entries(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    raw = manifest.get("scenes") or []
    entries: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("scene"), dict):
            entries.append(item["scene"])
        elif isinstance(item, dict):
            entries.append(item)
    return entries


def _receipt_by_scene(receipt: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for item in receipt.get("receipts") or []:
        if isinstance(item, dict) and item.get("scene"):
            out[str(item["scene"])] = item
    return out


def _fmt_range(rng: list[float] | tuple[float, float] | None, units: str | None) -> str:
    if not rng or len(rng) != 2:
        return ""
    u = f" {units}" if units else ""
    return f"[{rng[0]:g}, {rng[1]:g}]{u}"


def _build_mesh_caption(
    fig_num: int, meta: dict[str, Any], rec: dict[str, Any], renderer: str, dpi: int
) -> tuple[str, str]:
    case_label = meta.get("case_label") or "computational case"
    section = meta.get("section") or "planar cross-section"
    topology = meta.get("topology") or "unstructured"
    total_cells = meta.get("total_cells") or rec.get("total_cells")
    cell_en = f", {int(total_cells):,} cells" if total_cells else ""
    cell_zh = f"，总单元数 {int(total_cells):,}" if total_cells else ""
    units = meta.get("length_units") or "m"
    xn = meta.get("x_name") or "x"
    yn = meta.get("y_name") or "z"
    ib = meta.get("inset_bounds") or rec.get("inset_bounds") or {}
    ix = ib.get("x")
    iy = ib.get("y")
    box_en = (
        f" ({xn} in [{ix[0]:.2f}, {ix[1]:.2f}] {units}, {yn} in [{iy[0]:.2f}, {iy[1]:.2f}] {units})"
        if ix and iy
        else ""
    )
    box_zh = (
        f"（{xn} ∈ [{ix[0]:.2f}, {ix[1]:.2f}] {units}，{yn} ∈ [{iy[0]:.2f}, {iy[1]:.2f}] {units}）"
        if ix and iy
        else ""
    )
    panels = meta.get("panels") or []
    if panels:
        en_parts: list[str] = []
        zh_parts: list[str] = []
        for idx, p in enumerate(panels):
            lbl = p.get("label", "")
            d_en = p.get("description_en") or p.get("role") or ""
            d_zh = p.get("description_zh") or d_en
            if idx == 0:
                en_parts.append(f"{lbl} {d_en}{box_en}")
                zh_parts.append(f"{lbl} {d_zh}{box_zh}")
            else:
                en_parts.append(f"{lbl} {d_en}")
                zh_parts.append(f"{lbl} {d_zh}")
        panels_en = "; ".join(en_parts)
        panels_zh = "；".join(zh_parts)
        en = (
            f"Fig. {fig_num}. Cross-sectional computational mesh of the {case_label} at {section} "
            f"({topology} topology{cell_en}): {panels_en} "
            f"(rendered offline via {renderer}, {dpi} DPI)."
        )
        zh = (
            f"图 {fig_num} {case_label}在 {section} 截面的计算网格（{topology} 拓扑{cell_zh}）："
            f"{panels_zh}（离线宿主侧渲染 {renderer}，{dpi} DPI）。"
        )
    else:
        en = (
            f"Fig. {fig_num}. Computational mesh of the {case_label} at {section} "
            f"({topology} topology{cell_en}; rendered via {renderer}, {dpi} DPI)."
        )
        zh = (
            f"图 {fig_num} {case_label}在 {section} 的计算网格（{topology} 拓扑{cell_zh}；"
            f"渲染器 {renderer}，{dpi} DPI）。"
        )
    return en, zh


def _build_contour_caption(
    fig_num: int, meta: dict[str, Any], rec: dict[str, Any], renderer: str, dpi: int
) -> tuple[str, str]:
    case_label = meta.get("case_label") or "computational case"
    var = meta.get("variable") or "scalar field"
    units = meta.get("units") or ""
    selection = meta.get("selection") or "section"
    assoc = meta.get("association") or "cell-centered"
    time_set = meta.get("time_set") or "steady state"
    cmap = meta.get("cmap") or "viridis"
    ref_clause = f", {meta['pressure_reference']}" if meta.get("pressure_reference") else ""
    rng = meta.get("display_range") or rec.get("display_range")
    shared = bool(meta.get("comparison_group"))
    rng_str = _fmt_range(rng, units)
    rng_en = f" using a shared color scale {rng_str}" if (shared and rng_str) else (f", color scale {rng_str}" if rng_str else "")
    rng_zh = f"，采用共享色标范围 {rng_str}" if (shared and rng_str) else (f"，色标范围 {rng_str}" if rng_str else "")
    panels = meta.get("panels") or []
    p_en = (": " + "; ".join(f"{p['label']} {p.get('description_en', '')}" for p in panels)) if panels else ""
    p_zh = ("：" + "；".join(f"{p['label']} {p.get('description_zh', p.get('description_en', ''))}" for p in panels)) if panels else ""
    u_en = f" ({units}{ref_clause}, {assoc}, {time_set})" if units else f" ({assoc}, {time_set})"
    u_zh = f"（单位 {units}{ref_clause}，{assoc}，{time_set}）" if units else f"（{assoc}，{time_set}）"
    en = (
        f"Fig. {fig_num}. Contours of {var}{u_en} for the {case_label} on {selection}"
        f"{rng_en} ({cmap}){p_en} (rendered via {renderer}, {dpi} DPI)."
    )
    zh = (
        f"图 {fig_num} {case_label}在 {selection} 上的 {var} 云图{u_zh}{rng_zh}"
        f"（色图 {cmap}）{p_zh}（渲染器 {renderer}，{dpi} DPI）。"
    )
    return en, zh


def _build_vector_caption(
    fig_num: int, meta: dict[str, Any], rec: dict[str, Any], renderer: str, dpi: int
) -> tuple[str, str]:
    case_label = meta.get("case_label") or "computational case"
    var = meta.get("variable") or "velocity"
    units = meta.get("units") or "m/s"
    selection = meta.get("selection") or "domain"
    time_set = meta.get("time_set") or "steady state"
    en = (
        f"Fig. {fig_num}. Steady-state streamlines / vector field colored by {var} ({units}, {time_set}) "
        f"for the {case_label} on {selection} (rendered via {renderer}, {dpi} DPI)."
    )
    zh = (
        f"图 {fig_num} {case_label}在 {selection} 上的稳态流线/矢量分布（按 {var} 着色，单位 {units}，{time_set}；"
        f"渲染器 {renderer}，{dpi} DPI）。"
    )
    return en, zh


def _build_xy_caption(
    fig_num: int, meta: dict[str, Any], rec: dict[str, Any], renderer: str, dpi: int
) -> tuple[str, str]:
    case_label = meta.get("case_label") or "computational case"
    xl = meta.get("x_label") or "x"
    xu = meta.get("x_units") or "-"
    yl = meta.get("y_label") or "y"
    yu = meta.get("y_units") or "-"
    sources = meta.get("series_sources") or []
    src_en = f" comparing {', '.join(sources)}" if sources else ""
    src_zh = f"（对比系列：{'、'.join(sources)}）" if sources else ""
    gci = meta.get("gci_summary")
    gci_en = ""
    gci_zh = ""
    if isinstance(gci, dict):
        gci_en = (
            f" Three-grid ASME V&V 20 analysis yields r21 = {gci['r21']:.2f}, r32 = {gci['r32']:.2f}, "
            f"observed order p = {gci['observed_order_p']:.2f}, and fine-grid GCI21 = {gci['gci_fine_21_pct']:.2f}% "
            f"(Fs = {gci.get('fs', 1.25):.2f})."
        )
        gci_zh = (
            f" ASME V&V 20 三套网格收敛性分析得 r21 = {gci['r21']:.2f}、r32 = {gci['r32']:.2f}、"
            f"实测阶数 p = {gci['observed_order_p']:.2f}、细网格不确定度 GCI21 = {gci['gci_fine_21_pct']:.2f}%"
            f"（Fs = {gci.get('fs', 1.25):.2f}）。"
        )
    en = (
        f"Fig. {fig_num}. Variation of {yl} ({yu}) versus {xl} ({xu}) for the {case_label}"
        f"{src_en}.{gci_en} (rendered via {renderer}, {dpi} DPI)."
    )
    zh = (
        f"图 {fig_num} {case_label}的 {yl}（{yu}）随 {xl}（{xu}）变化曲线{src_zh}。{gci_zh}"
        f"（渲染器 {renderer}，{dpi} DPI）。"
    )
    return en, zh


def build_captions(
    manifest: dict[str, Any],
    receipt: dict[str, Any],
    *,
    start_index: int = 1,
    manifest_path: str | None = None,
    receipt_path: str | None = None,
) -> dict[str, Any]:
    scenes = _scene_entries(manifest)
    rec_map = _receipt_by_scene(receipt)
    top_renderer = str(manifest.get("renderer") or "host-matplotlib")
    records: list[dict[str, Any]] = []

    for offset, scene in enumerate(scenes):
        fig_num = start_index + offset
        name = str(scene.get("name") or f"figure-{fig_num}")
        rec = rec_map.get(name, {})
        meta = dict(scene.get("caption_meta") or {})
        kind = str(meta.get("kind") or scene.get("kind") or "mesh")
        renderer = str(meta.get("renderer") or rec.get("renderer") or top_renderer)
        dpi = int(round(float(rec.get("effective_dpi_x") or meta.get("dpi") or scene.get("dpi") or 600)))

        if kind == "mesh":
            en, zh = _build_mesh_caption(fig_num, meta, rec, renderer, dpi)
        elif kind == "contour":
            en, zh = _build_contour_caption(fig_num, meta, rec, renderer, dpi)
        elif kind in ("vector", "streamline", "vector_streamline"):
            en, zh = _build_vector_caption(fig_num, meta, rec, renderer, dpi)
        elif kind == "xy":
            en, zh = _build_xy_caption(fig_num, meta, rec, renderer, dpi)
        else:
            en, zh = _build_mesh_caption(fig_num, meta, rec, renderer, dpi)

        latex_en_body = re.sub(r"^Fig\.\s*\d+\.\s*", "", en)
        latex_zh_body = re.sub(r"^图\s*\d+\s*", "", zh)

        records.append(
            {
                "figure_number": fig_num,
                "scene": name,
                "kind": kind,
                "renderer": renderer,
                "caption_meta": meta,
                "dpi": dpi,
                "unit_style": meta.get("unit_style", "bracket"),
                "publication_mode": bool(meta.get("publication_mode", scene.get("publication_mode", False))),
                "in_figure_suptitle": meta.get("in_figure_suptitle"),
                "comparison_group": meta.get("comparison_group"),
                "display_range": meta.get("display_range") or rec.get("display_range"),
                "panels": [p.get("label") for p in (meta.get("panels") or []) if p.get("label")],
                "caption_en": en,
                "caption_zh": zh,
                "latex_en": f"\\caption{{{latex_en_body}}}",
                "latex_zh": f"\\caption{{{latex_zh_body}}}",
            }
        )

    return {
        "schema_version": 1,
        "tool": "caption_builder.py",
        "source_manifest": manifest_path,
        "source_receipt": receipt_path,
        "captions": records,
    }


def render_captions_markdown(bundle: dict[str, Any]) -> str:
    lines = ["# Publication Figure Captions", ""]
    for item in bundle.get("captions") or []:
        lines.append(f"## Figure {item['figure_number']} (`{item['scene']}`)")
        lines.append("")
        lines.append(f"- **EN**: {item['caption_en']}")
        lines.append(f"- **ZH**: {item['caption_zh']}")
        lines.append(f"- **LaTeX (EN)**: `{item['latex_en']}`")
        lines.append(f"- **Metadata**: kind=`{item['kind']}`, renderer=`{item['renderer']}`, dpi=`{item['dpi']}`, unit_style=`{item['unit_style']}`")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build standardized bilingual CFD figure captions from manifest and receipt.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--start-index", type=int, default=1)
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    bundle = build_captions(
        manifest,
        receipt,
        start_index=args.start_index,
        manifest_path=str(args.manifest.resolve()),
        receipt_path=str(args.receipt.resolve()),
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "captions.json").write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.out_dir / "captions.md").write_text(render_captions_markdown(bundle), encoding="utf-8")
    print(json.dumps({"status": "OK", "count": len(bundle["captions"]), "out_dir": str(args.out_dir.resolve())}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
