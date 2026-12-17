"""Publication-grade 600 DPI mesh figure renderer with global + zoomed inset view (Phase A).

Renders a planar slice mesh from a saved Fluent CFF pair (or a synthetic 2D polygon
mesh for testing) with:
- Elsevier/CJA column presets (elsevier-1col / 1.5col / 2col) at 600 DPI;
- Sans-serif typography (Arial/Helvetica >= 7 pt) and TrueType PDF embedding;
- Global mesh view + red callout box + zoomed-in inset highlighting local/near-wall mesh;
- Colormap policy guard: jet, rainbow, hsv, gist_rainbow and fluent are refused;
- Manifest and render-receipt JSON compatible with ``figure_qc.py manifest --floor 600``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import PolyCollection
from matplotlib.patches import Rectangle
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
PKG_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))
from omp_platform.render._viz_common import BANNED_CMAPS, reject_banned_cmap  # noqa: E402

JOURNAL_PRESETS: dict[str, tuple[float, float]] = {
    "elsevier-1col": (3.54, 2.65),
    "elsevier-1.5col": (5.51, 3.67),
    "elsevier-2col": (7.48, 4.50),
}
DISCOURAGED_COLORMAPS = BANNED_CMAPS | frozenset({"nipy_spectral"})


def check_colormap_policy(cmap: str | None) -> list[str]:
    if not cmap:
        return []
    key = cmap.strip().lower().removesuffix("_r").split("[", 1)[0]
    if key in DISCOURAGED_COLORMAPS:
        return [
            f"colormap {cmap!r} is not perceptually uniform; prefer viridis/cividis/batlow "
            "(sequential) or coolwarm/roma (diverging)"
        ]
    return []


def format_axis_label(name: str, units: str | None, unit_style: str = "bracket") -> str:
    if unit_style not in ("bracket", "paren"):
        raise ValueError("unit_style must be 'bracket' or 'paren'")
    if not units:
        return name
    return f"{name} [{units}]" if unit_style == "bracket" else f"{name} ({units})"


def render_mesh_with_inset(
    polygons_2d: list[np.ndarray],
    *,
    out_dir: Path,
    stem: str,
    title: str,
    xlabel: str | None = None,
    ylabel: str | None = None,
    x_name: str = "x",
    y_name: str = "z",
    length_units: str = "m",
    unit_style: str = "bracket",
    inset_xlim: tuple[float, float] | None = None,
    inset_ylim: tuple[float, float] | None = None,
    preset: str = "elsevier-1.5col",
    dpi: int = 600,
    cmap: str | None = None,
    scalar_values: np.ndarray | None = None,
    bar_title: str | None = None,
    publication_mode: bool = False,
    case_label: str | None = None,
    section_label: str | None = None,
    topology: str = "poly-hexcore",
    total_cells: int | None = None,
) -> dict[str, Any]:
    if preset not in JOURNAL_PRESETS:
        raise ValueError(f"preset must be one of {sorted(JOURNAL_PRESETS)}")
    if not polygons_2d:
        raise ValueError("polygons_2d must be non-empty")
    if cmap:
        reject_banned_cmap(cmap)
    w_in, h_in = JOURNAL_PRESETS[preset]
    cmap_warnings = check_colormap_policy(cmap)
    resolved_xlabel = xlabel if xlabel is not None else format_axis_label(x_name, length_units, unit_style)
    resolved_ylabel = ylabel if ylabel is not None else format_axis_label(y_name, length_units, unit_style)
    out_dir.mkdir(parents=True, exist_ok=True)

    all_pts = np.vstack(polygons_2d)
    xmin, ymin = all_pts.min(axis=0)
    xmax, ymax = all_pts.max(axis=0)
    xspan = max(float(xmax - xmin), 1e-9)
    yspan = max(float(ymax - ymin), 1e-9)

    if inset_xlim is None or inset_ylim is None:
        # Default zoom: near-wall region at the +x rim
        ix0, ix1 = float(xmax - 0.22 * xspan), float(xmax + 0.02 * xspan)
        yc = 0.5 * float(ymin + ymax)
        iy0, iy1 = yc - 0.14 * yspan, yc + 0.14 * yspan
    else:
        ix0, ix1 = inset_xlim
        iy0, iy1 = inset_ylim

    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "axes.labelsize": 8,
            "axes.titlesize": 8.5,
            "xtick.labelsize": 7,
            "ytick.labelsize": 7,
        }
    )

    fig, (ax_main, ax_zoom) = plt.subplots(
        1, 2, figsize=(w_in, h_in), dpi=dpi, gridspec_kw={"width_ratios": [1.35, 1.0]}
    )
    try:
        for ax, lw in ((ax_main, 0.22), (ax_zoom, 0.45)):
            if scalar_values is not None:
                pc = PolyCollection(
                    polygons_2d,
                    array=np.asarray(scalar_values, dtype=float),
                    cmap=cmap or "cividis",
                    edgecolors="#1e293b",
                    linewidths=lw,
                )
            else:
                pc = PolyCollection(
                    polygons_2d,
                    facecolors="#eef4fa",
                    edgecolors="#1e3a5f",
                    linewidths=lw,
                )
            ax.add_collection(pc)
            ax.set_aspect("equal", adjustable="box")
            ax.set_xlabel(resolved_xlabel)
            ax.set_ylabel(resolved_ylabel)

        ax_main.set_xlim(xmin - 0.04 * xspan, xmax + 0.04 * xspan)
        ax_main.set_ylim(ymin - 0.04 * yspan, ymax + 0.04 * yspan)
        ax_main.add_patch(
            Rectangle((ix0, iy0), ix1 - ix0, iy1 - iy0, fill=False, edgecolor="#dc2626", linewidth=1.1)
        )

        ax_zoom.set_xlim(ix0, ix1)
        ax_zoom.set_ylim(iy0, iy1)
        for spine in ax_zoom.spines.values():
            spine.set_edgecolor("#dc2626")
            spine.set_linewidth(1.0)

        if publication_mode:
            ax_main.set_title("(a)", loc="left", fontsize=8.5, fontweight="bold", pad=4)
            ax_zoom.set_title("(b)", loc="left", fontsize=8.5, fontweight="bold", pad=4)
        else:
            ax_main.set_title("Global section mesh")
            ax_zoom.set_title("Zoomed near-wall inset")

        if scalar_values is not None:
            cbar = fig.colorbar(pc, ax=[ax_main, ax_zoom], fraction=0.03, pad=0.03)
            if bar_title:
                cbar.set_label(bar_title, fontsize=7.5)

        if publication_mode:
            fig.tight_layout()
        else:
            fig.suptitle(title, fontsize=8.5, fontweight="bold")
            fig.tight_layout(rect=[0, 0, 1, 0.94])

        png_path = out_dir / f"{stem}.png"
        pdf_path = out_dir / f"{stem}.pdf"
        fig.savefig(png_path, format="png", dpi=dpi)
        fig.savefig(pdf_path, format="pdf", dpi=dpi)
    finally:
        plt.close(fig)

    from matplotlib import image as mpimg

    arr = mpimg.imread(png_path)
    px_h, px_w = int(arr.shape[0]), int(arr.shape[1])
    panels = [
        {"label": "(a)", "role": "global_mesh", "description_en": "global section mesh with red callout box", "description_zh": "截面全局网格（红框标示局部放大区域）"},
        {"label": "(b)", "role": "near_wall_inset", "description_en": "magnified view of near-wall prism boundary layers and transition cells", "description_zh": "近壁棱柱边界层及过渡单元局部放大图"},
    ]
    caption_meta = {
        "kind": "mesh" if scalar_values is None else "contour",
        "case_label": case_label or "Computational domain",
        "section": section_label or "planar cross-section",
        "topology": topology,
        "total_cells": total_cells,
        "section_polygons": len(polygons_2d),
        "x_name": x_name,
        "y_name": y_name,
        "length_units": length_units,
        "unit_style": unit_style,
        "inset_bounds": {
            "x": [round(float(ix0), 2), round(float(ix1), 2)],
            "y": [round(float(iy0), 2), round(float(iy1), 2)],
        },
        "panels": panels,
        "renderer": "host-matplotlib-mesh-inset",
        "dpi": dpi,
        "publication_mode": publication_mode,
        "in_figure_suptitle": None if publication_mode else title,
    }
    manifest = {
        "schema_version": 1,
        "renderer": "host-matplotlib-mesh-inset",
        "scenes": [
            {
                "scene": {
                    "name": stem,
                    "kind": "mesh" if scalar_values is None else "contour",
                    "preset": preset,
                    "dpi": dpi,
                    "print_inches": w_in,
                    "print_height_inches": h_in,
                    "dpi_floor": dpi,
                    "cmap": cmap,
                    "publication_mode": publication_mode,
                    "caption_meta": caption_meta,
                }
            }
        ],
    }
    receipt = {
        "schema_version": 1,
        "receipts": [
            {
                "scene": stem,
                "renderer": "host-matplotlib-mesh-inset",
                "publication_mode": publication_mode,
                "files": [str(png_path), str(pdf_path)],
                "pixels": [px_w, px_h],
                "print_inches": [w_in, h_in],
                "effective_dpi_x": round(px_w / w_in, 1),
                "effective_dpi_y": round(px_h / h_in, 1),
                "polygon_count": len(polygons_2d),
                "total_cells": total_cells,
                "inset_bounds": {"x": [ix0, ix1], "y": [iy0, iy1]},
                "warnings": cmap_warnings,
            }
        ],
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "render-receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return receipt["receipts"][0]


def render_cff_slice_mesh_inset(
    case_path: Path,
    *,
    out_dir: Path,
    stem: str = "stack-y30-mesh-inset",
    y_plane: float = 30.0,
    preset: str = "elsevier-1.5col",
    dpi: int = 600,
    publication_mode: bool = False,
    unit_style: str = "bracket",
    case_label: str | None = None,
    topology: str = "poly-hexcore",
) -> dict[str, Any]:
    import pyvista as pv
    import vtk

    reader = vtk.vtkFLUENTCFFReader()
    reader.SetFileName(str(case_path.resolve()))
    reader.UpdateInformation()
    reader.DisableAllCellArrays()
    reader.Update()
    mb = pv.wrap(reader.GetOutput())
    grid = next(
        mb[i] for i in range(len(mb)) if mb[i] is not None and isinstance(mb[i], pv.UnstructuredGrid) and mb[i].n_cells > 0
    )
    total_cells = int(grid.n_cells)
    sliced = grid.slice(normal=[0.0, 1.0, 0.0], origin=[0.0, y_plane, 0.0])
    pts = np.asarray(sliced.points, dtype=float)
    faces = np.asarray(sliced.faces, dtype=np.int64)
    polys: list[np.ndarray] = []
    idx = 0
    while idx < len(faces):
        n = int(faces[idx])
        ids = faces[idx + 1 : idx + 1 + n]
        # Project (x, z) for y-normal plane
        polys.append(pts[ids][:, [0, 2]])
        idx += n + 1
    return render_mesh_with_inset(
        polys,
        out_dir=out_dir,
        stem=stem,
        title=f"{case_path.stem}: y = {y_plane:g} m Section Mesh & Near-Wall Inset",
        x_name="x",
        y_name="z",
        length_units="m",
        unit_style=unit_style,
        preset=preset,
        dpi=dpi,
        publication_mode=publication_mode,
        case_label=case_label or "Stack baseline case",
        section_label=f"y = {y_plane:g} m",
        topology=topology,
        total_cells=total_cells,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--stem", default="section-mesh-inset")
    parser.add_argument("--y-plane", type=float, default=30.0)
    parser.add_argument("--preset", choices=sorted(JOURNAL_PRESETS), default="elsevier-1.5col")
    parser.add_argument("--dpi", type=int, default=600)
    parser.add_argument("--publication-mode", action="store_true", help="Suppress suptitle/filename and add (a)/(b) panel labels")
    parser.add_argument("--unit-style", choices=["bracket", "paren"], default="bracket")
    parser.add_argument("--case-label", default=None, help="Human-readable case label for caption metadata (never raw filename)")
    parser.add_argument("--topology", default="poly-hexcore")
    args = parser.parse_args()
    rec = render_cff_slice_mesh_inset(
        args.case,
        out_dir=args.out_dir.resolve(),
        stem=args.stem,
        y_plane=args.y_plane,
        preset=args.preset,
        dpi=args.dpi,
        publication_mode=args.publication_mode,
        unit_style=args.unit_style,
        case_label=args.case_label,
        topology=args.topology,
    )
    print(json.dumps(rec, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
