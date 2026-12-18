"""Adversarial Vision Critic — structured figure/recipe audit and declarative JSON patcher.

Inspects render receipts, figure_composer recipes, and journal_figure_audit reports
to flag visual/scientific redlines and emit minimal declarative recipe patches
plus a structured prompt for multimodal visual falsification.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .colormap_policy import is_banned, replacement_for

AUTOFIX_DPI = 600
SPARSE_LAYOUT_KEYS = ("wspace", "hspace")
SPARSE_LAYOUT_VALUE = 0.02
PDF_SIZE_LIMIT_BYTES = 5 * 1024 * 1024


def _add_patch_op(
    patch_ops: list[dict[str, Any]],
    seen_paths: set[str],
    path: str,
    value: Any,
) -> None:
    if path in seen_paths:
        return
    seen_paths.add(path)
    patch_ops.append({"path": path, "value": value})


def _sparse_layout_ops(recipe: dict[str, Any] | None) -> list[dict[str, Any]]:
    layout = recipe.get("layout") if isinstance(recipe, dict) else None
    if not isinstance(layout, dict):
        layout = {}
    ops: list[dict[str, Any]] = []
    for key in SPARSE_LAYOUT_KEYS:
        current = layout.get(key)
        try:
            too_loose = current is None or float(current) > SPARSE_LAYOUT_VALUE
        except (TypeError, ValueError):
            too_loose = True
        if too_loose:
            ops.append({"path": f"layout.{key}", "value": SPARSE_LAYOUT_VALUE})
    return ops


@dataclass(frozen=True)
class CriticFinding:
    code: str
    severity: str  # blocker | major | minor
    target: str
    message: str
    suggested_patch: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def inspect_png_image(image_path: str | Path) -> dict[str, Any]:
    """Read pixel/metadata diagnostics from a rendered PNG (width, height, DPI, ink fraction)."""
    from PIL import Image
    import numpy as np

    src = Path(image_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Image not found: {src}")
    with Image.open(src) as img:
        width, height = img.size
        dpi = img.info.get("dpi")
        rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
    non_white = float(np.mean(np.any(rgb < 248, axis=-1)))
    non_black = float(np.mean(np.any(rgb > 8, axis=-1)))
    return {
        "path": str(src),
        "width_px": int(width),
        "height_px": int(height),
        "dpi": [round(float(d), 1) for d in dpi] if isinstance(dpi, (tuple, list)) else None,
        "non_white_fraction": round(non_white, 4),
        "non_black_fraction": round(non_black, 4),
        "size_bytes": src.stat().st_size,
    }


def critique_figure(
    *,
    recipe: dict[str, Any] | None = None,
    render_receipt: dict[str, Any] | None = None,
    audit_report: dict[str, Any] | None = None,
    image_path: str | Path | None = None,
    min_width_px: int = 800,
    min_dpi: float = 150.0,
    pdf_size_bytes: int | None = None,
) -> dict[str, Any]:
    """Run adversarial rule-based critique and emit declarative recipe patch ops."""
    findings: list[CriticFinding] = []
    patch_ops: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    if recipe:
        if recipe.get("journal_preset") and recipe.get("suptitle") and recipe.get("show_suptitle", False):
            findings.append(
                CriticFinding(
                    "journal.internal-suptitle", "major", "recipe.suptitle",
                    "Journal preset figure enables internal suptitle; move title to manuscript caption.",
                    {"show_suptitle": False},
                )
            )
            patch_ops.append({"path": "show_suptitle", "value": False})

        for p_idx, panel in enumerate(recipe.get("panels") or []):
            inv_x = bool(panel.get("invert_x"))
            inv_y = bool(panel.get("invert_y"))
            for l_idx, layer in enumerate(panel.get("layers") or []):
                cmap = str(layer.get("cmap") or "")
                if is_banned(cmap):
                    replacement = replacement_for(layer)
                    findings.append(
                        CriticFinding(
                            "colormap.banned", "blocker", f"panels[{p_idx}].layers[{l_idx}].cmap",
                            f"Banned non-perceptual colormap {cmap!r}; replace with {replacement!r}.",
                            {"cmap": replacement},
                        )
                    )
                    patch_ops.append({"path": f"panels[{p_idx}].layers[{l_idx}].cmap", "value": replacement})
                if layer.get("kind") == "vector" and layer.get("angles") == "uv" and (inv_x or inv_y):
                    findings.append(
                        CriticFinding(
                            "vector.inverted-uv", "blocker", f"panels[{p_idx}].layers[{l_idx}].angles",
                            "angles='uv' with inverted axis flips vector orientation; enforce angles='xy'.",
                            {"angles": "xy", "scale_units": "xy", "pivot": "mid"},
                        )
                    )
                    patch_ops.extend(
                        [
                            {"path": f"panels[{p_idx}].layers[{l_idx}].angles", "value": "xy"},
                            {"path": f"panels[{p_idx}].layers[{l_idx}].scale_units", "value": "xy"},
                            {"path": f"panels[{p_idx}].layers[{l_idx}].pivot", "value": "mid"},
                        ]
                    )
                if layer.get("kind") == "contour" and layer.get("smooth") is False and not layer.get("diagnostic_facets"):
                    findings.append(
                        CriticFinding(
                            "contour.flat-facets", "major", f"panels[{p_idx}].layers[{l_idx}].smooth",
                            "Publication contour has smooth=False without diagnostic_facets flag.",
                            {"smooth": True},
                        )
                    )
                    patch_ops.append({"path": f"panels[{p_idx}].layers[{l_idx}].smooth", "value": True})

    if render_receipt:
        for fig in render_receipt.get("figures") or render_receipt.get("receipts") or []:
            name = str(fig.get("scene") or fig.get("name") or "figure")
            dist = fig.get("distribution") or {}
            clip_hi = dist.get("clipped_above_fraction") or 0.0
            clip_lo = dist.get("clipped_below_fraction") or 0.0
            if clip_hi > 0.05 or clip_lo > 0.05:
                findings.append(
                    CriticFinding(
                        "colorbar.excessive-clipping", "major", name,
                        f"Display range clips >5% of samples (low={clip_lo:.1%}, high={clip_hi:.1%}); verify frozen scale.",
                    )
                )
            if (fig.get("outline_loops") or 0) > 1:
                findings.append(
                    CriticFinding(
                        "geometry.multiple-outline-loops", "major", name,
                        f"outline_loops={fig.get('outline_loops')} (>1); inspect cut-plane seam welding.",
                    )
                )

    seen_paths = {
        str(op.get("path"))
        for op in patch_ops
        if isinstance(op, dict) and isinstance(op.get("path"), str)
    }
    sparse_ops = _sparse_layout_ops(recipe)
    sparse_patch = {op["path"]: op["value"] for op in sparse_ops}

    if audit_report:
        ink = audit_report.get("non_white_fraction")
        if isinstance(ink, (int, float)) and ink < 0.10:
            findings.append(
                CriticFinding(
                    "layout.sparse-canvas", "major", "audit.non_white_fraction",
                    f"Sparse canvas ink density {ink:.3f} < 0.10; tighten margins or figsize.",
                    dict(sparse_patch) or None,
                )
            )
            for op in sparse_ops:
                _add_patch_op(patch_ops, seen_paths, op["path"], op["value"])
        if (audit_report.get("text_overlaps") or 0) > 0:
            findings.append(
                CriticFinding(
                    "layout.text-overlap", "blocker", "audit.text_overlaps",
                    f"Detected {audit_report.get('text_overlaps')} overlapping PDF text bounding boxes.",
                )
            )

    image_stats: dict[str, Any] | None = None
    if image_path is not None:
        image_stats = inspect_png_image(image_path)
        if image_stats["non_white_fraction"] < 0.02 or image_stats["non_black_fraction"] < 0.02:
            findings.append(
                CriticFinding(
                    "image.blank-frame", "blocker", str(image_path),
                    f"Rendered frame appears nearly blank (non_white={image_stats['non_white_fraction']:.4f}, non_black={image_stats['non_black_fraction']:.4f}).",
                )
            )
        elif image_stats["non_white_fraction"] < 0.08:
            findings.append(
                CriticFinding(
                    "layout.sparse-canvas", "major", str(image_path),
                    f"Sparse canvas ink density {image_stats['non_white_fraction']:.3f} < 0.08; tighten margins.",
                    dict(sparse_patch) or None,
                )
            )
            for op in sparse_ops:
                _add_patch_op(patch_ops, seen_paths, op["path"], op["value"])
        recipe_dpi = (
            float(recipe["dpi"])
            if isinstance(recipe, dict) and isinstance(recipe.get("dpi"), (int, float))
            else None
        )
        should_bump_dpi = recipe_dpi is None or recipe_dpi < AUTOFIX_DPI
        if image_stats["width_px"] < min_width_px:
            findings.append(
                CriticFinding(
                    "image.low-resolution", "major", str(image_path),
                    f"Image width {image_stats['width_px']}px < {min_width_px}px publication floor.",
                    {"dpi": AUTOFIX_DPI} if should_bump_dpi else None,
                )
            )
            if should_bump_dpi:
                _add_patch_op(patch_ops, seen_paths, "dpi", AUTOFIX_DPI)
        dpi_vals = image_stats.get("dpi")
        if isinstance(dpi_vals, list) and dpi_vals and min(dpi_vals) < min_dpi:
            findings.append(
                CriticFinding(
                    "image.low-dpi", "major", str(image_path),
                    f"Image DPI {dpi_vals} below minimum {min_dpi:.0f} DPI floor.",
                    {"dpi": AUTOFIX_DPI} if should_bump_dpi else None,
                )
            )
            if should_bump_dpi:
                _add_patch_op(patch_ops, seen_paths, "dpi", AUTOFIX_DPI)

    if isinstance(pdf_size_bytes, (int, float)) and pdf_size_bytes > PDF_SIZE_LIMIT_BYTES:
        findings.append(
            CriticFinding(
                "pdf.size-budget",
                "major",
                "export.pdf",
                (
                    f"PDF size {int(pdf_size_bytes)} bytes exceeds {PDF_SIZE_LIMIT_BYTES} bytes; "
                    "enable style['rasterize_contours'] to downsample contour layers."
                ),
                {"style": {"rasterize_contours": True}},
            )
        )
        _add_patch_op(patch_ops, seen_paths, "style.rasterize_contours", True)

    has_blocker = any(f.severity == "blocker" for f in findings)
    has_major = any(f.severity == "major" for f in findings)
    verdict = "revise" if (has_blocker or has_major) else "recommend-evidence-complete"
    return {
        "tool": "vision_critic",
        "verdict": verdict,
        "finding_count": len(findings),
        "findings": [f.to_dict() for f in findings],
        "patch_ops": patch_ops,
        "image_stats": image_stats,
        "multimodal_checklist": [
            "Verify vector arrow direction against quadrant_mean_vectors in two opposite sectors.",
            "Confirm identical colorbar range and quiver scale across A/B comparison panels.",
            "Inspect 600-DPI detail crops for text clipping, wall overhang, and seam artifacts.",
            "Check Grayscale and Deuteranopia strips for monotonic luminance readability.",
        ],
    }
