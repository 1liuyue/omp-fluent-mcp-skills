# Journal Publication Figure Standards & CFD Craft

## 1. Pre-Plotting Figure Contract Template

Freeze this contract in the run/recipe notes before writing plotting code:
- **Scientific Claim**: one sentence stating the physical mechanism or validation comparison shown.
- **Publisher, Preset & Archetype**: `journal_preset`, `archetype`, `print_inches` (checking `height <= 240 mm` for Elsevier), `dpi`, `formats` (`["pdf", "eps", "png", "tiff"]`), `panel_label_pos` (`"outside"` | `"inside"`).
- **Dimensionless Basis**: characteristic length/velocity scales (`coord_scale`, `coord_origin`, e.g. `x/D`, `z/D`, `U/U_ref`) without mutating source arrays.
- **Field & Scale Semantics**: per-layer `scale_mode` (`linear` | `log` | `symlog`), `discrete_levels` / `boundaries` (`BoundaryNorm`), `center_zero` / `linthresh`, colormap, `rasterize_contours`, `colorbar_location` (`bottom` | `right`).
- **Overlays, Callouts & Uncertainty**: `callout_connectors`, `highlight_boxes`, probe/chord overlays, and curve `error_definition` (e.g. `GUM expanded uncertainty U, k = 2, 95% CI` or `GCI 95%`).

## 2. Publisher Geometry, Typography, DPI & Linewidth Specs

| Preset | 1-col | 1.5-col | 2-col | Max Height | Panel Label | Min / Body Font | Min Line | Formats & Color |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `nature-*` | `89 mm` (`3.50 in`) | `120 mm` (`4.72 in`) | `183 mm` (`7.20 in`) | `247 mm` | `a`, `b`, `c` | `>= 5.0 pt` / `7 pt` | `>= 0.5 pt` | `<= 5 MB` PDF (Type 42), RGB LZW-TIFF |
| `science-*` | `57 mm` (`2.25 in`) | `121 mm` (`4.76 in`) | `184 mm` (`7.24 in`) | `233 mm` | `A`, `B`, `C` | `>= 5.0 pt` / `7 pt` | `>= 0.5 pt` | `<= 5 MB` PDF (Type 42), EPS, TIFF |
| `elsevier-*` | `90 mm` (`3.54 in`) | `140 mm` (`5.51 in`) | `190 mm` (`7.48 in`) | **`240 mm`** | `(a)`, `(b)`, `(c)` | `>= 6.0 pt` / `~7 pt` | `>= 0.5 pt` | PDF / **EPS** (Type 42), **RGB** LZW-TIFF (never CMYK) |
| `elsevier-ga` | `127 mm` (`5.00 in`) × `50.8 mm` (`2.00 in`) | — | — | `531+ px` high | optional | `>= 10.0 pt` | `>= 0.75 pt` | TIFF / EPS / PDF, `>= 1328x531 px`, `>= 300 DPI`, RGB |
| `asme-*` | `82.6 mm` (`3.25 in`) | — | `171.5 mm` (`6.75 in`) | `229 mm` | `(a)`, `(b)`, `(c)` | `>= 6.0 pt` / `7 pt` | `>= 0.5 pt` | `<= 5 MB` PDF (Type 42), 600 DPI TIFF |
| `thesis-cn` | `145 mm` (`5.71 in`) | — | `145 mm` (`5.71 in`) | `210 mm` | `(a)`, `(b)`, `(c)` | `>= 6.5 pt` / `8 pt` | `>= 0.5 pt` | `<= 5 MB` PDF / 600 DPI PNG |

### Elsevier *Measurement* (IMEKO) Specific Rules
- **3-Tier Artwork DPI Floors**: Halftones (3D/photos) `>= 300 DPI` (`1063 / 1654 / 2244 px` for 1 / 1.5 / 2 col); Combination art (CFD contours + text/axes) `>= 500 DPI` (`1772 / 2756 / 3740 px` — our `600 DPI` default exceeds this); Pure bitmap Line Art `>= 1000 DPI` (prefer vector PDF/EPS).
- **Graphical Abstract (`elsevier-ga`)**: Minimum `1328 x 531 px` (~`2.5:1` landscape), scaled to `500 x 200 px` on ScienceDirect TOC. Never place `"Graphical Abstract"` or a title inside the image; verify readability via `journal_figure_audit.py --graphical-abstract`.
- **Metrology & SI Discipline (VIM / GUM)**: Experimental/validation data must report uncertainty per GUM (JCGM 100, stating coverage factor `k = 2`, 95% CI in caption; disclose if error bars are smaller than markers). Enforce strict SI units with a space between value and unit (`y = 40 m`, `20 °C`, never `y=40m`, `20°C`, or `Angle (0)`).
- **Separate Captions & Whole-Manuscript Consistency**: Never put captions inside figures (`captions_out: "captions.md"` exports them separately). Run `journal_figure_audit.py --batch-dir <figures_dir>` to verify uniform font family, panel-label style, and unit brackets across all figures in the paper.

## 3. 8 Reusable CFD Figure Archetypes (`templates/`)

| Archetype | Reference Pattern | Best Use | Key Composer Primitives |
| --- | --- | --- | --- |
| `locator_matrix` | *Measurement* Fig. 8, 9 | Multi-elevation cross-section evolution | Left 3D translucent locator (`image`) + right `MxN` `framed_minimal` slices + bottom shared `BoundaryNorm` colorbar + smart `clabel` |
| `hero_callout` | *Measurement* Fig. 1, 3, 7 | Geometry/mesh overview, 3D streamlines + zooms + orthogonal slices | Asymmetric `GridSpec` + cross-panel dashed `callout_connectors` + grouped `colorbar_group` |
| `scheme_matrix` | *Measurement* Fig. 10, 12 | Sampling/probe scheme comparison on one flow field | `2x4` `framed_minimal` grid reusing 1 cached `.npz` + `points_numbered` / `concentric_rings` / `chord` + `highlight_boxes` |
| `parametric_row` | *Measurement* Fig. 5, 6 | Load / Re / geometry parameter sweep row | `1x3` or `1x4` `framed_minimal` row + shared bottom discrete colorbar + `clabel` |
| `gallery_3d` | *Measurement* Fig. 14 | Multi-variant 3D acoustic planes or geometry gallery | `2x5` `image` grid rendered from single camera pose via `paraview_render.py batch` |
| `oblique_plane_paths` | *Measurement* Fig. 16, 17 | Oblique / acoustic plane contours + chord lines | `2x2` contours + `chord` + `triad` + per-pair `colorbar_group` |
| `validation_xy` | *Measurement* Fig. 2, 4 | Mesh independence & field vs CFD validation | `axis_mode: "boxed"` (inward ticks) + `redundant_encoding: true` + GUM `yerr_col` + `error_definition` |
| `graphical_abstract` | Elsevier TOC | High-level visual summary | `journal_preset: "elsevier-ga"` (`5.0 x 2.0 in`), left-to-right 3-stage flow, large `>= 10 pt` text |

## 4. Fluid Mechanics Journal Craft (JFM / PoF / AIAA / Crameri)

| Feature | Recommended Implementation | Anti-Pattern to Reject |
| --- | --- | --- |
| Dense CFD contours in PDF | `"rasterize_contours": true` at `dpi: 600` (`set_rasterized(True)` keeps text/axes/isolines vector) | Pure vector polygon export creating `> 10 MB` PDFs or choppy low-DPI bitmaps |
| Smooth nodal contours & wall outlines | Convert `cell_data_to_point_data()` before slicing, plot `tricontourf` with values clipped to `[vmin + 1e-5*span, vmax - 1e-5*span]` (prevents white peak holes), and draw clean analytical/outer-wall outlines | Flat cell-centered `tripcolor(shading="flat")` mosaic faceting, white holes at `>= vmax`, or raw `extract_feature_edges` plotting internal hexcore hanging-node speckles |
| Quantitative contour readability | Smooth filled or discrete `BoundaryNorm` (`discrete_levels: 10–14`) + crisp outer wall boundary; add sparse, collision-free auto-contrast `clabel` (4–7 levels) for quantitative readout | Dense unlabeled gray iso-lines (clutter) or wall-colliding black `clabel` text |
| Chinese thesis math & legends | Use LaTeX mathtext (`r"$\times 10^{-6}$"`) with font sized so subscripts/superscripts stay `>= 6.5 pt`; reserve legend band inside the canvas via `constrained_layout` `rect` | Unicode superscripts missing from `Microsoft YaHei` (tofu glyphs) or `fig.legend(bbox_to_anchor>1.0)` cropped when `bbox_inches` is fixed |
| Unidirectional scalar | `viridis`, `cividis`, `plasma[0.05:0.84]`, `cmc.batlow` (strictly monotonic lightness for grayscale & CVD) | `jet`, `rainbow`, full bright-yellow endpoints on white vector plots |
| Colorbar ticks & format | 5–7 clean rounded major ticks, SI units in title (`Variable (unit)`), fixed decimals (`{:.1f}`) | Crowded 12+ ticks, raw scientific notation on ordinary ranges, inconsistent sibling ranges |
| Signed / diverging field | `RdBu_r`, `coolwarm`, `cmc.vik` + `"center_zero": true` (`TwoSlopeNorm`) | Asymmetric linear norm shifting `0` off neutral white |
| Multi-decade / spiked field | `"scale_mode": "log"` (`LogNorm`) or `"scale_mode": "symlog"` + `"linthresh"` (`SymLogNorm`) | Linear range squashing boundary-layer / vortex-core gradients |
| Global + local detail | Cross-panel `callout_connectors` to a dedicated zoom panel (preferred on circular/closed domains) or non-overlapping `insets` | Covering circular domains with an inset box or mismatched color limits |
| Multi-series curves | Okabe-Ito palette + `"redundant_encoding": true` + `axis_mode: "boxed"` (Elsevier) or `"clean"` + `yerr_col` | Color-only distinction, hidden uncertainty definition |

## 5. 3D PyVista & ParaView Studio Rendering & Batch Engine

- For batch/high-volume rendering, use a host-provided ParaView batch renderer when available (for example a `paraview_render.py batch --case <cas.h5> --spec <batch.json> --out <dir>` helper) to load `.cas.h5/.dat.h5` **once** (zero Ansys license) and batch-export: (a) multi-elevation or oblique `.npz` slices (with thin-slab `Clip (Crinkleclip=1) -> Tetrahedralize -> Slice -> CellDatatoPointData` and optional derived scalars like `flow_deviation_angle`), (b) transparent 3D translucent-shell geometry locators with elevation highlight rings, and (c) 3D streamlines or multi-variant 3D acoustic-plane galleries.
- In PyVista (`fluent_viz_worker.py`), enable `"projection": "parallel"`, `"anti_aliasing": "ssaa"`, optional `"ssao"`/`"edl"`, `"show_scalar_bar": false`, `"transparent_background": true`, then compose in `figure_composer.py` for unified Matplotlib typography and colorbars.

## 6. Mandatory 4-Pass Pre-Submission QA & Composition Redlines

1. **Incremental Recipe Discipline**: refine figures by editing declarative JSON fields (`discrete_levels`, `cbar_ticks`, `callout_connectors`, `highlight_boxes`) rather than regenerating whole scripts.
2. **Pass 1 — Typography, Collision, SI & Lineweight**: `layout_overlaps == []`, `text_overlaps == []`, `min_linewidth_pt >= 0.5`, `min_font_pt >= publisher floor`, `height_mm <= 240 mm` (Elsevier), zero SI/glyph typos (`Angle (0)`, missing SI spaces).
3. **Pass 2 — Data & Physical Fidelity**: `center_zero` places `0` at white, sibling panels share frozen color ranges, `quadrant_mean_vectors` match streamlines, and zoom connectors never cross ROI interiors.
4. **Pass 3 — Accessibility & Monochrome Print**: inspect `Original | Grayscale | Deuteranopia` (`--preview-out`), native 600-DPI `--crops-dir` crops (and `500x200 px` TOC preview for Graphical Abstracts); grayscale dynamic range `>= 0.15`, adaptive ink floor (`>= 0.10` contours, `>= 0.04` minimalist XY), zero suspected rainbow maps.
5. **Pass 4 — Format, RGB & Manuscript Batch Hygiene**: PDF `<= 5 MB` (Type 42, zero Type 3), RGB LZW-TIFF (zero alpha, never CMYK), EPS vector optional; run `python -m omp_platform.render.journal_figure_audit --batch-dir` across all manuscript figures + `python -m omp_platform.checks.figure_qc`. Clean script output is `EVIDENCE-COMPLETE`; visual inspection by a named approver is required for `PASS`.

## 7. Specialized Physics Figure Rules

- **Compressible shocks**: display `|grad rho|` (numerical schlieren) on log/symlog scale and overlay `Ma = 1.0` sonic contour.
- **Multiphase / VOF free surfaces**: overlay explicit `alpha = 0.5` interface isoline and label wet vs dry walls.
- **Axisymmetric domains**: mirror half-domain across symmetry axis and disclose mirroring in caption.
- **Acoustic & turbomachinery modal spectra (Tyler-Sofrin)**: 2D `(m, n)` modal heatmaps or faceted stem plots with SPL (`dB re 20 uPa`) and window disclosure; avoid 3D random-color `ax.plot3D`.

## 8. Flow-Metrology & Elsevier Measurement Micro-Craft Checklist

- **Coordinate triad parity & aspect compensation**: unify axis label case across 3D locators (`X, Y, Z`) and 2D slice matrices (`X, Y`, `X, Z`, `Y, Z`); on tall portrait 3D panels (e.g., 1:2 stack locators), aspect-compensate the normalized `Z`-axis arrow height so `X/Y/Z` appear visually balanced with tight label offsets, and place every 2D/3D triad strictly in clean whitespace outside cylinder rims and contour boundaries.
- **Flat rectangular colorbars (Elsevier / *Measurement* parity)**: default to flat rectangular discrete colorbars (`colorbar_extend: "neither"`, no pointed end triangles) with symmetric rounded endpoints matching major ticks (e.g., `[12, 24]` with `discrete_levels: 12` and ticks `12, 14, ..., 24`) across sibling figures; reserve `extend="both"/"max"` only when out-of-range clipping must be explicitly flagged.
- **Pitot vs. ultrasonic separation**: show Pitot equal-area traverse layouts on horizontal circular cross-sections as pure high-contrast dots (no cluttering rings/connecting lines) with a crimson dashed `Recommended` box around top orthogonal cross schemes; show ultrasonic transit-time layouts in a dedicated figure combining borderless 3D translucent-shell chord planes with 2D rectangular acoustic-path-plane contours and diagonal beams.
- **Quadrature terminology accuracy**: never conflate **Gauss-Jacobi** (`d/R = ±0.309017, ±0.809017`, normalized area weights `0.13820, 0.36180`) with **OWICS** (`d/R = ±0.303783, ±0.799639`); keep titles, captions, and weights mathematically consistent.
- **3D orientation, headroom & zero-overlap stats**: orient the camera so the primary flow inlet faces outward toward the viewer across all 3D figures; reserve `>= 8%` top headroom for a full-shafted `↑ Outlet` arrow above the rim; place mesh statistics boxes in clean panel whitespace (never crossing a slender shaft) and add explicit height dimensions (`H = ...`), `Inlet`/`Outlet` arrows, and structural callouts (`Prism BL`, `Hexcore`).
- **Cross-figure narrative & print hygiene**: use italic math variables in axis labels (`Elevation $z$ (m)`), mark the featured sampling elevation (e.g. `z = 45 m`) with a subtle dotted reference line on axial error curves, keep all isolines `>= 0.50 pt` and all annotation fonts `>= 6.0 pt` (Elsevier floor), and overlay sparse isolines + dashed recirculation boxes on longitudinal slices.
- **v2.0 Two-layer cache, parallel suite & native primitives**: separate heavy CFF extraction into a content-addressed Layer-1 cache (`cff_slice_batch.extract_suite_cache`) and run Layer-2 composition + 4-Pass QA in parallel (`_figkit.suite_runner.run_chimney_suite`, supporting `--only` hot-reload, `--theme measurement-elsevier|thesis-cn`, idempotent `captions.md`, and `qa/review_board.html`). Use native `triad_3d` (physical-inch aspect compensation) and `polar_edge_arrow` instead of hand-coded arrow dictionaries, and order suites semantically (`fig01_geometry_mesh` through `fig07_ultrasonic_paths`, including `fig04_swirl_angle_matrix` with the `15°` EN ISO 16911-1 isoline).

## 9. Acceptance Checklist (judgement, recorded before submission)

A clean 4-Pass audit is `EVIDENCE-COMPLETE`, not acceptance. Acceptance is a per-figure
judgement: open **every panel** at 100 %, mark every item below, and record it in
`qa/acceptance.json`. `python -m omp_platform.render.figure_acceptance <run_dir>` refuses the suite until each
rendered figure has an entry with the matching archetype, a non-`receipt-only`
`inspection_method`, `panels_reviewed` equal to the rendered panel count, and every required
item `true`, and the entry's `review_subject` matches the current run revision, normalized
recipe digest, panel IDs and rendered artifact digests. Generate the skeleton with `--write-template`
(which records the current `review_subject`), then fill it by looking. If the recipe or any rendered
artifact changes afterwards, the old checklist is reported as `STALE` and keeps its history; entries
without `review_subject` are reported as `UNVERIFIED` and cannot be marked submission-ready. Machine QA
is recorded separately (`machine_qa`) and never substitutes for the human checklist.

Universal items (every archetype):

| Item id | Passes when |
| --- | --- |
| `panel_completeness` | Every panel shows its subject; no empty, placeholder or cut-off panel |
| `units_and_legend` | Every field carries its unit and every plotted series its legend entry |
| `no_blank_or_clipped` | No blank region beyond declared headroom, no clipped label, tick or arrow |

Archetype items (both required, on top of the universal three):

| Archetype | Item id | Passes when |
| --- | --- | --- |
| `locator_matrix` | `lighting_and_translucency` | The 3D locator reads as a solid body: shaded lighting, translucent shell, visible internal slices |
| | `shared_colorbar_and_clabel` | All slices share one frozen range and the clabels are legible on every panel |
| `hero_callout` | `connectors_clear_of_roi` | Callouts never cross the region of interest and land on the feature they name |
| | `dimensions_and_flow_arrows` | `Inlet`/`Outlet` arrows follow the real boundary normals; dimensions and structural callouts are present |
| `scheme_matrix` | `sampling_layout_fidelity` | Point counts and directions match the declared scheme; no rings or connecting lines on contour panels |
| | `recommended_box_and_labels` | The recommended schemes are boxed and every panel is labelled with its scheme name |
| `parametric_row` | `frozen_ranges_across_panels` | Sibling panels share one range and one colorbar |
| | `parameter_labels_per_panel` | Each panel states its parameter value |
| `gallery_3d` | `consistent_camera_pose` | All variants share one pose and one scale |
| | `legible_slice_planes` | Slice planes stay distinguishable from the background and from each other |
| `oblique_plane_paths` | `chord_planes_and_beams` | Chord planes and beams correspond to the physical acoustic paths |
| | `per_pair_colorbars` | Each path pair carries its own declared range |
| `validation_xy` | `uncertainty_definition_visible` | The uncertainty basis (GUM `k = 2` / GCI) is stated and bars are not smaller than their markers |
| | `axes_and_ticks_inward` | Boxed axes with inward ticks, and every axis label names its quantity |
| `graphical_abstract` | `toc_readable_at_500px` | Text is readable after the 500 x 200 px TOC downscale |
| | `no_title_or_caption_inside` | No title, caption, or `Graphical Abstract` heading inside the image |

Completion criterion: **every rendered figure has an entry whose every required item is
`true`, and `python -m omp_platform.render.figure_acceptance` exits 0.** An incomplete checklist is a handover at
`EVIDENCE-COMPLETE`, never a submitted figure.
