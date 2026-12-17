"""One-command offline publication figure pack pipeline (P1-2).

Chains:
1. Publication-mode 600 DPI mesh-inset rendering (or reuses an existing manifest/receipt);
2. ``figure_qc.py manifest --floor <dpi>`` -> ``<run_dir>/figure-qc.json``;
3. ``caption_builder.py`` -> ``<run_dir>/captions/captions.{json,md}``;
4. ``caption_qc.py`` -> ``<run_dir>/caption-qc.json``;
5. Concise ``<run_dir>/report.md`` so the local dashboard discovers and displays
   all figures, DPI/renderer metadata, bilingual captions, and dual QC badges.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import caption_builder
import caption_qc
import mesh_inset_figure


def run_publish_pack(
    *,
    run_dir: Path,
    case_path: Path | None = None,
    manifest_path: Path | None = None,
    receipt_path: Path | None = None,
    stem: str = "stack-y30-mesh-inset-pub",
    y_plane: float = 30.0,
    preset: str = "elsevier-1.5col",
    dpi: int = 600,
    unit_style: str = "bracket",
    case_label: str = "stack baseline case",
    topology: str = "poly-hexcore",
) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)

    if manifest_path is None or receipt_path is None:
        if case_path is None:
            raise ValueError("Provide either --case or both --manifest and --receipt")
        fig_dir = run_dir / "figures" / "mesh-inset"
        mesh_inset_figure.render_cff_slice_mesh_inset(
            case_path.resolve(),
            out_dir=fig_dir,
            stem=stem,
            y_plane=y_plane,
            preset=preset,
            dpi=dpi,
            publication_mode=True,
            unit_style=unit_style,
            case_label=case_label,
            topology=topology,
        )
        manifest_path = fig_dir / "manifest.json"
        receipt_path = fig_dir / "render-receipt.json"
    else:
        manifest_path = manifest_path.resolve()
        receipt_path = receipt_path.resolve()

    # 1. figure_qc.py manifest --floor <dpi>
    figure_qc_script = ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks" / "figure_qc.py"
    qc_proc = subprocess.run(
        [
            sys.executable,
            str(figure_qc_script),
            "manifest",
            "--manifest",
            str(manifest_path),
            "--receipt",
            str(receipt_path),
            "--floor",
            str(dpi),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if not qc_proc.stdout.strip():
        raise RuntimeError(f"figure_qc.py produced no JSON output: {qc_proc.stderr}")
    fig_qc_data = json.loads(qc_proc.stdout)
    (run_dir / "figure-qc.json").write_text(json.dumps(fig_qc_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 2. caption_builder
    manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    receipt_doc = json.loads(receipt_path.read_text(encoding="utf-8"))
    bundle = caption_builder.build_captions(
        manifest_doc,
        receipt_doc,
        manifest_path=str(manifest_path),
        receipt_path=str(receipt_path),
    )
    cap_dir = run_dir / "captions"
    cap_dir.mkdir(parents=True, exist_ok=True)
    (cap_dir / "captions.json").write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (cap_dir / "captions.md").write_text(caption_builder.render_captions_markdown(bundle), encoding="utf-8")

    # 3. caption_qc
    cap_qc_data = caption_qc.audit_captions(bundle, receipt_doc)
    (run_dir / "caption-qc.json").write_text(json.dumps(cap_qc_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 4. concise report.md
    overall_ok = (
        fig_qc_data.get("status") == "EVIDENCE-COMPLETE"
        and cap_qc_data.get("status") == "EVIDENCE-COMPLETE"
    )
    report_lines = [
        f"# Publication Figure Pack — `{run_dir.name}`",
        "",
        f"- **figure_qc ({dpi} DPI floor)**: `{fig_qc_data.get('status')}` (`figures_checked={fig_qc_data.get('figures_checked')}`)",
        f"- **caption_qc (QC-1..QC-7)**: `{cap_qc_data.get('status')}` (`fail={cap_qc_data.get('fail_count')}, warn={cap_qc_data.get('warn_count')}`)",
        f"- **Manifest**: `{manifest_path}`",
        f"- **Captions**: `captions/captions.md` & `captions/captions.json`",
        "",
        "## Generated Captions",
        "",
    ]
    for item in bundle.get("captions") or []:
        report_lines.append(f"- **Fig. {item['figure_number']} (`{item['scene']}`)**: {item['caption_en']}")
        report_lines.append(f"  - **ZH**: {item['caption_zh']}")
    report_lines.append("")
    report_lines.append("> 机械检查最高支撑 `EVIDENCE-COMPLETE`；最终物理与出版 `PASS` 仍需人工开图复查。")
    (run_dir / "report.md").write_text("\n".join(report_lines) + "\n", encoding="utf-8")

    return {
        "status": "EVIDENCE-COMPLETE" if overall_ok else "FAIL",
        "run_dir": str(run_dir),
        "figure_qc_status": fig_qc_data.get("status"),
        "caption_qc_status": cap_qc_data.get("status"),
        "captions_count": len(bundle.get("captions") or []),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="One-command publication figure + dual QC + bilingual caption pack.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--case", type=Path, default=None)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--receipt", type=Path, default=None)
    parser.add_argument("--stem", default="stack-y30-mesh-inset-pub")
    parser.add_argument("--y-plane", type=float, default=30.0)
    parser.add_argument("--preset", default="elsevier-1.5col")
    parser.add_argument("--dpi", type=int, default=600)
    parser.add_argument("--unit-style", choices=["bracket", "paren"], default="bracket")
    parser.add_argument("--case-label", default="stack baseline case")
    parser.add_argument("--topology", default="poly-hexcore")
    args = parser.parse_args()

    summary = run_publish_pack(
        run_dir=args.run_dir,
        case_path=args.case,
        manifest_path=args.manifest,
        receipt_path=args.receipt,
        stem=args.stem,
        y_plane=args.y_plane,
        preset=args.preset,
        dpi=args.dpi,
        unit_style=args.unit_style,
        case_label=args.case_label,
        topology=args.topology,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if summary["status"] == "EVIDENCE-COMPLETE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
