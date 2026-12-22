"""Shared print checks and export for solution and study figures."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from ..security import atomic_copy_file, atomic_write_text, resolve_confined_path
from ..verdicts import MECHANICAL_MAX_VERDICT
from .audit import check_text_bbox_collisions
from .mpl_helpers import collect_text_bboxes
from .render_worker import execute_render_worker


def inspect_print(png: Path, spec: dict) -> dict:
    """Check actual PNG dimensions and PDF page, embedded font programs and selectable text."""
    import pymupdf
    from PIL import Image

    with Image.open(png) as image:
        pixels = image.size
        dpi = image.info.get("dpi")
        if not dpi or any(abs(d - spec["dpi"]) > 0.1 for d in dpi):
            raise ValueError("PNG resolution does not match preset")
        image.verify()
    with pymupdf.open(png.with_suffix(".pdf")) as doc:
        if len(doc) != 1:
            raise ValueError("Expected a single PDF page")
        page = doc[0]
        width_mm = page.rect.width * 25.4 / 72
        if (abs(width_mm - spec["width_mm"]) > .05 or
                any(abs(px - pt * spec["dpi"] / 72) > 1.1
                    for px, pt in zip(pixels, (page.rect.width, page.rect.height)))):
            raise ValueError("Print dimensions do not match preset")
        fonts = page.get_fonts()
        if not fonts or any(f[2] == "Type3" or not doc.extract_font(f[0])[3] for f in fonts):
            raise ValueError("Missing embedded font or Type 3 font")
        spans = [span for block in page.get_text("dict", flags=0)["blocks"]
                 for line in block.get("lines", []) for span in line["spans"] if span["text"].strip()]
        if not spans or any("\ufffd" in s["text"] for s in spans):
            raise ValueError("Missing or undecodable PDF text")
        sizes = sorted({round(s["size"], 2) for s in spans})
        if any(abs(s - spec["font_size_pt"]) > .1 for s in sizes):
            raise ValueError(f"Unexpected point sizes in PDF: {sizes}")
    return dict(width_mm=round(width_mm, 2), png_pixels=list(pixels), dpi=round(dpi[0], 2),
                pdf_fonts=sorted({font[3] for font in fonts}), font_sizes_pt=sizes,
                font_substitutions=spec["font_substitutions"], formats=spec["export"])


def publish(store, figure, recipe, *, producer, field_axes=()):
    """Freeze one layout at print size. Promote only a checked set of files to the render worker."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    spec = recipe["preset_spec"]
    key = recipe["figure_id"]
    figure.set_dpi(spec["dpi"])
    FigureCanvasAgg(figure)
    boxes, size = collect_text_bboxes(figure)
    qc = check_text_bbox_collisions(boxes, canvas_size=size)
    # When both axes label the lower-left endpoint, give the x labels an extra line.
    adjusted = False
    for i, ax in enumerate(figure.axes):
        if any(pair['a'].startswith(f'ax{i}_x_tick_') and pair['b'].startswith(f'ax{i}_y_tick_')
               for pair in qc['collisions']):
            ax.tick_params(axis='x', pad=spec['font_size_pt'])
            adjusted = True
    if adjusted:
        boxes, size = collect_text_bboxes(figure)
        qc = check_text_bbox_collisions(boxes, canvas_size=size)
    if qc["verdict"] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError(f"Print layout failed: {qc}")
    recipe["text_qc"] = qc
    figure.set_layout_engine("none")
    rgb = np.asarray(figure.canvas.buffer_rgba())[:, :, :3]
    coverage = []
    for ax in field_axes:
        x0, y0, x1, y1 = map(round, ax.bbox.extents)
        # Exclude the frame. A physically uniform field may still be a valid coloured panel.
        inset = min(round(spec["dpi"] / 72), min(x1 - x0, y1 - y0) // 5)
        region = rgb[::-1][y0+inset:y1-inset, x0+inset:x1-inset]
        if not region.size or not np.any(region < 250):
            raise ValueError("Blank field panel")
        coverage.append(round(float(np.mean(np.any(region < 250, axis=2))), 6))
    recipe["field_ink_fraction"] = coverage

    base = resolve_confined_path(store.run_dir / "result/figures", [store.run_dir])
    base.mkdir(parents=True, exist_ok=True)
    path = resolve_confined_path(base / f"{key}.recipe.json", [base])
    with TemporaryDirectory(dir=base) as directory:
        png = Path(directory) / f"{key}.png"
        for fmt in spec["export"]:
            figure.savefig(png.with_suffix("." + fmt), dpi=spec["dpi"])
        recipe["print_qc"] = inspect_print(png, spec)
        atomic_write_text(path, json.dumps(recipe, indent=2, allow_nan=False))
        store.register_artifact(path=path, role="figure_recipe", producer=producer)

        def draw(_, target):
            for fmt in spec["export"]:
                atomic_copy_file(png.with_suffix("." + fmt), target.with_suffix("." + fmt))

        return execute_render_worker(store.run_dir, figure_id=key, render_callable=draw)
