# Journal Publication Figure Standards & CFD Craft

## 1. Pre-Plotting Figure Contract Template

Freeze this contract in the run/recipe notes before writing plotting code:
- **Scientific Claim**: one sentence stating the physical mechanism or validation comparison shown.
- **Publisher & Geometry**: `journal_preset`, column (`1col`/`1.5col`/`2col`), `print_inches`, `dpi`, `formats` (`["pdf", "png", "tiff"]`), `panel_label_pos` (`"outside"` | `"inside"`).
- **Dimensionless Basis**: characteristic length/velocity scales (`coord_scale`, `coord_origin`, e.g. `x/D`, `z/D`, `U/U_ref`) without mutating source arrays.
- **Field & Scale Semantics**: per-layer `scale_mode` (`linear` | `log` | `symlog`), `center_zero` / `linthresh`, colormap, `rasterize_contours`.
- **Zoomed Insets & Uncertainty**: target `insets` `[xlim, ylim, bounds]` and curve `error_definition` (`GCI 95%`, `mean +/- 1 std`).

## 2. Publisher Geometry, Typography, DPI & Linewidth Specs

| Preset | 1-col | 1.5-col | 2-col | Panel Label | Min Font | Min Line | PDF Size / Formats |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `nature-*` | `89 mm` (`3.50 in`) | `120 mm` (`4.72 in`) | `183 mm` (`7.20 in`) | `a`, `b`, `c` | `>= 5.0 pt` | `>= 0.5 pt` | `<= 5 MB` PDF (Type 42), RGB LZW-TIFF |
| `science-*` | `57 mm` (`2.25 in`) | `121 mm` (`4.76 in`) | `184 mm` (`7.24 in`) | `A`, `B`, `C` | `>= 5.0 pt` | `>= 0.5 pt` | `<= 5 MB` PDF (Type 42), EPS, TIFF |
| `elsevier-*` | `90 mm` (`3.54 in`) | `140 mm` (`5.51 in`) | `190 mm` (`7.48 in`) | `(a)`, `(b)`, `(c)` | `>= 6.0 pt` | `>= 0.5 pt` | `<= 5 MB` PDF (Type 42), RGB LZW-TIFF |
| `asme-*` | `82.6 mm` (`3.25 in`) | `—` | `171.5 mm` (`6.75 in`) | `(a)`, `(b)`, `(c)` | `>= 6.0 pt` | `>= 0.5 pt` | `<= 5 MB` PDF (Type 42), 600 DPI TIFF |
| `thesis-cn` | `145 mm` (`5.71 in`) | `—` | `145 mm` (`5.71 in`) | `(a)`, `(b)`, `(c)` | `>= 6.5 pt` | `>= 0.5 pt` | `<= 5 MB` PDF / 600 DPI PNG |

## 3. Fluid Mechanics Journal Craft (JFM / PoF / AIAA / Crameri)

| Feature | Recommended Implementation | Anti-Pattern to Reject |
| --- | --- | --- |
| Dense CFD contours in PDF | `"rasterize_contours": true` at `dpi: 600` (`set_rasterized(True)` keeps text/axes/isolines vector) | Pure vector polygon export creating `> 10 MB` PDFs or choppy low-DPI bitmaps |
| Smooth filled contours | Pure smooth filled contour + crisp outer wall boundary only (`isolines = 0` by default); add 1–2 explicit labeled threshold lines (e.g., `v=0` recirculation boundary) only when physically required | Default uniform unlabeled gray iso-lines overlaid on color contours (clutter and faceted triangle kinks under zoom) |
| Unidirectional scalar | `viridis`, `cividis`, `plasma[0.05:0.84]`, `cmc.batlow` (strictly monotonic lightness for grayscale & CVD) | `jet`, `rainbow`, full `plasma`/`viridis` bright yellow on white vector plots; `turbo` for strict journal print (non-monotonic lightness; exploratory/slides only) |
| Colorbar ticks & format | 5–7 clean rounded major ticks, SI units in title (`Variable (unit)`), fixed decimals (`{:.1f}` / `%.1f`) unless spanning orders of magnitude | Crowded 12+ ticks, raw scientific notation (`2.8e+01`) on ordinary ranges, or missing units |
| Signed / diverging field | `RdBu_r`, `coolwarm`, `cmc.vik` + `"center_zero": true` (`TwoSlopeNorm`) | Asymmetric linear norm shifting `0` off neutral white |
| Multi-decade / spiked field | `"scale_mode": "log"` (`LogNorm`) or `"scale_mode": "symlog"` + `"linthresh"` (`SymLogNorm`) | Linear range squashing boundary-layer / vortex-core gradients into uniform color |
| Global + local detail | `"insets": [{"xlim": [...], "ylim": [...], "bounds": [...]}]` sharing parent `norm`/`cmap` | Separate unlinked zoom figures or mismatched inset color limits |
| Multi-series curves | Okabe-Ito palette + `"redundant_encoding": true` + `"clean_spines": true` + `yerr_col`/`ylow_col` | Color-only distinction, hidden uncertainty definition, cluttered box spines |

## 4. 3D PyVista & ParaView Studio Rendering & Composition

- Enable `"projection": "parallel"` (orthographic engineering fidelity, no perspective foreshortening) and `"anti_aliasing": "ssaa"` for crisp rims and streamlines.
- Use `"ssao": true` (ambient occlusion contact shadows on walls) and `"edl": true` (Eye-Dome Lighting depth outlines on Q-criterion or dense streamtube bundles); in ParaView 3D translucent-shell scenes, enable depth peeling and `Tube` streamtubes with local `Tetrahedralize` + bounded integration steps (`0.05–0.25`) to prevent polyhedral wall-penetration artifacts.
- **ParaView 2D slice craft (Fluent CFF / Poly-Hexcore)**: use thin-slab `Clip (Crinkleclip=1) -> Tetrahedralize -> Slice` to eliminate non-convex polyhedral slice holes; slice outer walls from `ExtractSurface` (clipped to the same ROI) rather than running `FeatureEdges` on the slice (avoids internal T-junction hanging-node fragments); set flat 2D lighting (`Ambient=1, Diffuse=0, Specular=0`) + `InterpolateScalarsBeforeMapping=1`; use `std::format` (`"{:.1f}"`) on ParaView 6.2+; enforce physical gravity/axis orientation (e.g., `CameraViewUp=[0,1,0]` for Y-up stacks).
- For 3D+2D composite figures, export bare 3D PNGs (`"show_scalar_bar": false`, `"title": ""`, `"show_outline": true`, or ParaView `--no-title --transparent`) and pair them in `figure_composer.py` (`"kind": "image"` with `"colorbar"`) so Matplotlib renders one shared typography and colorbar.

## 5. Mandatory 4-Pass Pre-Submission QA & Composition Redlines

1. **Incremental Recipe Discipline**: refine figures by editing declarative JSON fields (`bounds`, `zoom`, `linthresh`, `coord_scale`, `cbar_ticks`) rather than regenerating whole plotting scripts (prevents quality drift and lost annotations).
2. **4 Composition Redlines**:
   - **No internal `suptitle`**: omit `caption` on `journal_preset` recipes (and `figure_composer.py` suppresses `fig.suptitle()` automatically unless `show_suptitle: true`); titles belong in manuscript captions (`journal_figure_avoid_internal_suptitle`).
   - **Canvas density floor (`non_white_fraction >= 0.10`, `--min-ink-fraction 0.10` default; allow `0.04` override only for minimalist bare XY curves)**: never ship 90%+ empty white space or tiny floating discs (`excessive_whitespace_sparse_canvas`).
   - **Clean rounded colorbar bounds**: let `_nice_bounds` / `_build_norm` snap linear ranges cleanly or supply explicit rounded `range` + `cbar_ticks` so extrema never pin one end while leaving the top hanging.
   - **No covering insets over closed/circular domains**: prefer an independent zoom panel (`xlim`/`ylim` + dashed `"rect"` ROI on parent) with added local physics (vectors/labeled contours); when an `inset` must be used, `BboxConnector` decouples display vs inverted data corners so connectors never cross ROI interiors (`inset_overlaps_visual_domain`).
   - **Mandatory native-DPI crop check**: pass `--crops-dir <dir>` to `scripts/journal_figure_audit.py` and visually inspect every 600-DPI crop before declaring `PASS`; thumbnails never count as QA.
3. **Pass 1 — Typography, Collision & Lineweight**: verify `layout_overlaps == []` in `render-receipt.json`, `text_overlaps == []`, `min_linewidth_pt >= 0.5`, uniform sans-serif font stack (`DejaVu Sans` matching mathtext), and `min_font_pt >= publisher floor`.
4. **Pass 2 — Data & Physical Fidelity**: confirm signed `center_zero` fields place `0` at white, `LogNorm`/`SymLogNorm` bounds preserve physics, vector `quadrant_mean_vectors` match streamlines, and zoom boxes/connectors never cross ROI interiors.
5. **Pass 3 — Accessibility & Monochrome Print**: inspect the 3-panel `--preview-out` (`Original | Grayscale | Deuteranopia`) from `scripts/journal_figure_audit.py`; require grayscale dynamic range `>= 0.15`, `non_white_fraction >= 0.10`, and pure white background preservation.
6. **Pass 4 — Format & Size Hygiene**: verify `journal_figure_audit.py` returns `EVIDENCE-COMPLETE` on PDF (`<= 5 MB`, zero Type 3 fonts, column width within `±3.5 mm`) and RGB LZW-TIFF (`>= 600 DPI`, zero alpha channel). `.omp/skills/fluent-sim-flow/scripts/figure_qc.py` returns `EVIDENCE-COMPLETE` when its checks are clean. Neither script status is the figure-gate `PASS`.

## Specialized Physics Figure Rules

- **Compressible shocks**: display density-gradient magnitude (`|grad rho|`, numerical schlieren) on log/symlog scale and overlay an explicit `Ma = 1.0` sonic contour line.
- **Multiphase / VOF free surfaces**: overlay the explicit `alpha = 0.5` interface isoline and clearly label wet vs dry wall regions when showing `IsoClip` views.
- **Axisymmetric / symmetric domains**: mirror half-domain views across the symmetry axis for publication clarity and disclose mirroring in the caption.
- **Acoustic & turbomachinery modal spectra (Tyler-Sofrin)**: use 2D `(m, n)` modal heatmaps or faceted stem plots with explicit SPL (dB re 20 uPa) and window disclosure (`None` for periodic DFT); avoid cluttered 3D random-color line plots (`ax.plot3D`).
