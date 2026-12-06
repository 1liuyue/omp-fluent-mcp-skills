---
name: journal-figure
description: Create, compose, and audit publication-ready scientific and CFD figures matching Nature, Science, Elsevier, JFM, PoF, AIAA, ASME, and thesis standards. Use when signing a Figure Contract, choosing journal presets, scientific colormaps (sequential, zero-centered diverging, log/symlog), zoomed insets, dimensionless coordinates, hybrid rasterized PDFs, 3D PyVista studio rendering, or running pre-submission PDF/TIFF and BBox/colorblind audits.
---

# Journal Figure Standards & 4-Pass Audit

Build truthful, accessible figures sized to the exact target column width before submission—never scale figures down afterward. Read [journal-standards.md](references/journal-standards.md) for the complete publisher specification table, Figure Contract template, JFM/PoF/AIAA rules, 3D PyVista studio settings, and 4-Pass checklist.

## Non-Negotiable Workflow

1. **Sign a Figure Contract & lock publisher spec first**
   - Before plotting, freeze: (a) scientific claim, (b) target `journal_preset` (`nature-*`, `science-*`, `elsevier-*`, `asme-*`, `thesis-cn`) and exact `print_inches`, (c) dimensionless coordinates (`coord_scale`, `coord_origin`, e.g. `x/D`, `z/D`), (d) field scale & colormap class, (e) zoomed `insets` (if any), and (f) deliverable formats (`["pdf", "png", "tiff"]`). Never guess journal column dimensions.
2. **Enforce scientific colormap, scaling & physical semantics**
   - **Sequential fields** (`|V|`, `T`, `k`, `y+`): perceptually uniform maps (`viridis`, `cividis`, `plasma[0.05:0.84]`, `cmc.*`); ban `jet`, `rainbow`, `hsv`.
   - **Signed / diverging fields** (`v_z`, `Δp`, vorticity, signed `%` errors): diverging maps (`RdBu_r`, `coolwarm`, `cmc.vik`) with `center_zero: true` (`TwoSlopeNorm`).
   - **Multi-decade / spiked fields** (`ε`, `y+`, vorticity fluctuations): use `scale_mode: "log"` (`LogNorm`) or `scale_mode: "symlog"` with explicit `linthresh` (`SymLogNorm`).
   - **Dense meshes**: set `rasterize_contours: true` on `contour` layers so filled faces rasterize at `600 DPI` while text, axes, isolines, and legends remain crisp vectors (`PDF <= 5 MB`).
   - **Lineweight & labels**: keep all lines `>= 0.5 pt`, prefer `panel_label_pos: "outside"` on dense plots, and pair Okabe-Ito curves with `redundant_encoding: true`, `clean_spines: true`, and `yerr_col`/`ylow_col`+`yhigh_col` uncertainty bands.
3. **Unify 3D PyVista studio renders with 2D Matplotlib layouts**
   - Render 3D oblique/stack scenes with `projection: "parallel"`, `anti_aliasing: "ssaa"`, optional `ssao`/`edl`, `show_outline: true`, and `show_scalar_bar: false` (plus `title: ""`), then mount via `figure_composer.py` `kind: "image"` with a unified Matplotlib `colorbar`.
4. **Modify declaratively & run the mandatory 4-Pass Submission Audit**
   - Patch recipe JSONs incrementally rather than rewriting plots from scratch (prevents quality drift and feature forgetting).
   - Enforce the **4 journal composition redlines**: (i) suppress/omit internal `suptitle` on `journal_preset` (title belongs in manuscript caption; `figure_composer.py` suppresses `suptitle` automatically unless `show_suptitle: true`), (ii) keep canvas ink/non-white density `non_white_fraction >= 0.10` (`--min-ink-fraction 0.10` default; use `--min-ink-fraction 0.04` only for minimalist pure XY curves; reject `< 10%` `excessive_whitespace_sparse_canvas`), (iii) use a dedicated zoom panel (`xlim`/`ylim` + dashed `rect` ROI) instead of covering circular/closed domains with an inset box, and (iv) always export & inspect native 600-DPI detail crops (`journal_figure_audit.py --crops-dir`), never judge solely from thumbnails.
   - Let linear colorbars auto-snap to clean rounded bounds + ticks (avoiding bottom-pinned / top-hanging limits) or declare explicit `range` + `cbar_ticks`.
   - Run `scripts/figure_composer.py` (`layout_overlaps`), `scripts/journal_figure_audit.py` (Type 42 fonts, `>= 0.5 pt` strokes, `<= 5 MB` PDF, zero PDF text BBox overlap, `non_white_fraction >= 0.10`, RGB LZW-TIFF, `--crops-dir` native-DPI detail crops, 3-panel accessibility strip), and `.omp/skills/fluent-sim-flow/scripts/figure_qc.py`. A clean `journal_figure_audit.py` or `figure_qc.py` result is `EVIDENCE-COMPLETE`, not a gate `PASS`. Inspect the final figure, every native-DPI crop, and `Original | Grayscale | Deuteranopia` strip before a named approver marks the figure gate `PASS`.
