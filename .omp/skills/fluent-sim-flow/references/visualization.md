# Offline figures from a saved case/data pair

Owns contour, vector, mesh, stack, and animation rendering from `.cas.h5`/`.dat.h5` without a Fluent session or license (`scripts/viz.py` + project worker).

## Renderer split & contract

- **2D vs 3D**: use Matplotlib (`python -m omp_platform.render.figure_composer` / `render_xy_plot`) for 2D planar contours, vectors, streamlines, curves, and 2D slice animations; reserve PyVista (`render_case_figure` / `python -m omp_platform.checks.viz`) for 3D oblique views, 3D walls, and multi-plane `stack` renders. Neither replaces a solver-native renderer when a claim depends on Fluent's own drawing, a live plane/iso-surface, or an interactive window.
- **Public facade only**: do not require or auto-install a separate visualization package, and never patch installed packages. If the environment already provides the optional `Graphics(session=file_session)` adapter, it may be used as a separate route; its failure does not upgrade field or figure evidence. The local baseline could install `ansys.fluent.visualization` but its import failed with a missing `_get_active_session`; probe import and treat that failure as an unavailable adapter, not as a reason to patch packages. Project workers bind only to `ansys.fluent.core.fields.field_data` (`ScalarFieldDataRequest`, `SurfaceFieldDataRequest`, `VectorFieldDataRequest`, `SurfaceDataType`); a missing symbol is a hard stop. `PathlinesFieldDataRequest`/batch probes are documented but the current worker does not implement offline pathlines; do not claim them without a live seed or an implemented worker.
- **Two layers**: `python -m omp_platform.checks.viz` (driver: scene validation, shared-range resolution, dispatch, receipt merge) calls the worker (`--worker` > `FLUENT_VIZ_WORKER` > bundled `omp_platform.render.fluent_viz_worker` > `scripts/fluent_viz_worker.py` project override, which uses `ansys-fluent-core`, `pyvista`, `vtk`). `--python` selects the worker interpreter; `extract` and `render` split environments when reader and renderer live apart.

## Commands & MCP route

Prefer the MCP `render_case_figure` tool when available (wraps the same worker, resolves `"range": "shared"` identically, returns manifest + per-figure QC receipts). For camera/zoom/colormap/range tweaks, pass the previous `manifest` path to re-render cached `.npz` arrays without re-reading case/data; changing `surfaces`, `field`, or `kind` is refused.

```bash
python -m omp_platform.checks.viz probe --case c.cas.h5 --data c.dat.h5
python -m omp_platform.checks.viz figure --case c.cas.h5 --data c.dat.h5 --scene scene.json --out runs/<run>/figures --formats png,pdf
python -m omp_platform.checks.viz extract --case ... --data ... --scene ... --out <dir>
python -m omp_platform.checks.viz render --manifest <dir>/manifest.json --formats png
python -m omp_platform.checks.viz animate --spec anim_spec.json --out runs/<run>/animations
```

`probe` must run one real scalar request before writing a scene; listing names alone is not proof.

## Scene schema

One JSON object or a list; paths resolve against CWD.

| Key | Applies to | Meaning |
| --- | --- | --- |
| `kind`, `name`, `surfaces` | all | `contour|vector|mesh|stack`; unique stem; Fluent surface names |
| `field` | contour, vector | scalar or vector field name |
| `node_values`, `smooth` | contour, stack | `node_values: false` (default) reads cells; `smooth: true` (default) renders area-weighted nodal interpolation (`interpolate_before_map=True`, `lighting=False`) while raw `distribution` stats stay untouched; set `smooth: false` only for mesh-facet diagnosis |
| `lines`, `isosurfaces` | contour | iso-lines instead of filled bands (default 20) |
| `skip`, `spatial_stride`, `spatial_bins`, `factor`, `arrow_fraction`, `scale_by_magnitude`, `in_plane` | vector | Poisson-disk thinning (`spatial_stride` number or `"auto"` across `spatial_bins`), glyph scale, planar projection (`in_plane: true` prevents pin-cushion distortion) |
| `range` | contour, vector | `null` (surface finite range), `[min, max]` (frozen), or `"shared"` (union across scenes sharing `(kind, field, canonical_unit)`) |
| `cmap`, `opacity`, `color`, `edges`, `show_outline`, `background`, `font_color` | all | styling; `show_outline` draws welded outer boundary loops |
| `view`, `up`, `zoom`, `size`, `title`, `bar_title`, `bar_format`, `show_scalar_bar`, `preset`, `font_scale` | all | framing (`isometric|xy|xz|yz|yx|zx|zy`), camera up vector, `"paper"` preset (left vertical bar, 11 labels), tick format (`%.1f`/`%.2f`), bar toggle |

- **3D stacks (`kind: "stack"`)**: render-only from existing `.npz` files via `layers: [{"npz", "role": "wall"|"contour", "array", "range", "color", "opacity", "bar_title", "cmap"}]`. Use oblique `isometric` projection with `up: [0, 1, 0]` for a Y-axis stack and optional `triad: true` (verify +Y points upward and clears geometry/bar). Identify true walls vs inlet/outlet caps from topology before rendering open tubes; inspect rims.

## Publication resolution & QC

Measure resolution at placed page size, never from nominal export `dpi`. Default floor: **600 dpi** for continuous-tone/mixed figures (prefer vector PDF/EMF for line-only plots, or 1200 dpi raster); venue specs override.

- **Keys**: `dpi` + `inches` (canvas), `print_inches` / `print_height_inches` (placed page size), `dpi_floor`, `tight` / `tight_margin`.
- **Formula**: `effective_dpi = embedded_pixel_width / placed_width_inches` (docx: `drawing_extent_cx / 914400`). Re-render when below target; upsampling is labelled `resized`, never `re-rendered`.

```bash
python -m omp_platform.checks.figure_qc manifest --manifest <dir>/manifest.json --receipt <dir>/render-receipt.json --floor 600 --out <run>/figure-qc-manifest.json
python -m omp_platform.checks.figure_qc figures --outputs <run>/outputs.json --run <run> --out <run>/figure-qc-outputs.json
python -m omp_platform.checks.figure_qc docx --file <report>.docx --floor 600 --out <run>/figure-qc.json
```

All QC commands exit non-zero on FAIL or UNKNOWN. `manifest` requires 1:1 scene-to-receipt parity and aspect-ratio parity; vector formats (PDF/EMF/SVG) are checked for non-empty graphic content.

### Distribution & figure-kind contracts

- The worker writes one measured `distribution` (and per-surface `distributions`) into `render-receipt.json` (`finite_count`, `non_finite_count`, `data_range`, `quantiles`, `near_low/high_fraction` inside effective display range, `clipped_below/above_fraction`, `association`, `sampling_weight`, `endpoint_definition`). MCP forwards this exact record without recomputing; missing records report `UNTESTED`, never zero; degenerate fields leave endpoint fractions `null` with `untested_reason`.
- Endpoint clustering above threshold warns for human review without rescaling comparison groups. Non-blocking visual warnings: `flat_cell_shading_check_if_diagnostic`, `welded_seam_vertices_inspect_visually`, `multiple_outline_loops_verify_topology`.
- `outputs.json.figures` declares `kind` (`contour|vector|mesh|stack|xy`), `renderer`, `variable`, `selection`, `time_or_set`, `location`, `view`, `range`, `clipping`, `units`, `source_data`, `render_receipt`, and `inspected: true` (`operator-visual|operator-review|vision-model`). `Cp` axes must state reference/dynamic-pressure basis; mesh figures omit field/colour bar; length annotations need units.

## Visual & adversarial QC rules

- **Seam welding & contours**: weld duplicate cut-plane seam vertices (`tolerance=1e-6`) before nodal averaging and boundary extraction; record `welded_duplicate_vertices` and `outline_loops`. Default filled contours render pure smooth color + crisp outer wall outline with zero unlabeled iso-lines (overlay 1–2 explicit physical-threshold lines only when requested). Open native-resolution crops to check facets vs pixels.
- **2D Matplotlib vectors (`figure_composer.py`)**: require `angles="xy"`, `scale_units="xy"`, `pivot="mid"` (`angles="uv"` with inverted axes is refused), frozen `scale` across panels with `quiverkey`, `boundary_margin` against wall overhang, and colour-bar parity (`velocity_in_plane_mag` vs explicit 3D `|V|`).
- **Colormaps, journal standards & 3D+2D**: use perceptually uniform sequential maps (`viridis`, `cividis`, `plasma[0.05:0.84]`, `cmc.batlow`) or zero-centered diverging maps (`RdBu_r`, `coolwarm` with `center_zero: true`); `jet`, `rainbow`, `hsv`, `gist_rainbow`, `fluent`, `fluent_rainbow` (and slices/`_r`) are rejected by `reject_banned_cmap` (`turbo` is exploratory/slides only, not grayscale-monotonic). Keep 5–7 rounded colorbar ticks with SI units. Mount clean 3D PyVista/ParaView renders (`show_scalar_bar: false` / `--no-title --transparent`) inside `python -m omp_platform.render.figure_composer` with one Matplotlib colorbar. For ParaView 6.x Fluent CFF polyhedral slices (`scripts/paraview_render.py`), use thin-slab `Clip -> Tetrahedralize -> Slice`, outer-shell wall lines, flat 2D lighting, and `std::format` labels. For full publisher presets, Okabe-Ito/uncertainty bands, and 4-Pass PDF/TIFF/CVD audit (`python -m omp_platform.render.journal_figure_audit`), follow the `journal-figure` skill.
- **Mesh & `y+` diagnostics**: pair spatial contour (`min_location`/`max_location`) with `histogram`/quantiles; label offline `mesh_geometry` as `surface-geometry-check` (never solver Orthogonal Quality/Skewness); distinguish post-solve measured wall `y+` from pre-solve sizing.
- **Adversarial checklist before `PASS`**: (1) verify vector signs in opposite sectors against `quadrant_mean_vectors` and streamlines (especially with `invert_x`/`invert_y`), (2) confirm shared `scale`/`range` + `quiverkey` across A/B panels, (3) verify arrow quantity matches colour-bar label/unit, (4) verify white-background contrast and zero wall overhang, (5) inspect first/middle/last animation frames and any scene with `welded_duplicate_vertices > 0` or `outline_loops > 1`.
- **Final docx/PDF**: the delivered document is the acceptance surface; regenerate and inspect PDF after any docx edit (Word can downsample/JPEG-compress figures). Close resident Office tools before external zip/XML edits; avoid parallel mutations; keep table captions above and figure captions below; sync narrative with layout changes.

## Offline vs live coverage

| Capability | Offline path | Live session |
| --- | --- | --- |
| filled contour, iso-lines, vectors, mesh | yes | yes |
| plane / iso-surface creation | no (no settings tree) | yes (`results.surfaces`, session-scoped) |
| Scheme field units & `GraphicsWindow` | no | yes (off-screen PNG/PDF) |
| monitor / XY curves | no | `Plots` API |
| pathlines | no (`KeyError: 'lines'` offline) | yes (with non-empty seed surface) |
| interactive windows | no | requires Qt backend |

A live post-processing session never authorizes model, boundary, or initialization changes. Never label an offline figure as solver-native.

## Failure handling

| Symptom | Action |
| --- | --- |
| `unknown surfaces` / `is not a scalar field` | re-run `probe`; use exact exposed names |
| `missing ['ScalarFieldDataRequest', ...]` | fix `CONTRACT` in project worker; never patch installed packages |
| `No module named 'pyvista'` / `worker not found` | point `--python` at worker env; set `--worker` or `FLUENT_VIZ_WORKER` |
| blank, clipped, or flat-line figure | align `view` to surface normal, check `zoom`/`size`/degenerate `range` |
| mismatched colour scales across panels | set `"range": "shared"` or explicit `[min, max]` |
| interior black boxes on cut-plane outline | enable seam vertex welding and check `outline_loops` |
| GIF coarse colour-bar bands | quantize with fixed colormap + grayscale 256-colour palette + `bar_format` |
| vector dots, grid stripes, or inverted arrows | set `in_plane: true`, Poisson-disk `spatial_stride`, `angles="xy"`, frozen `shared_vector_scale`, and check `quadrant_mean_vectors` |

## Composite figures, replication, animations & derived metrics

- **A–F taxonomy**: `A` single overlaid panel (`figure_composer.py`), `B` single-axis curve (`render_xy_plot`/`figure_composer.py`), `C` multi-panel shared-colorbar comparison (`render_case_figure`/`figure_composer.py`), `D` visual + linked curve (`figure_composer.py`), `E` multi-curve/bar/histogram/spectrum (`figure_composer.py`), `F` synthesis with explicit `analysis_purpose` (`figure_composer.py`). Overlays must match surface, coordinates, time/set, region, and source.
- **Reference replication**: reference images set layout/view/palette only; never extract or fabricate CFD values/geometry from pixels; record deviations in `plot_spec.json` and handover.
- **Animations**: declare `animation_kind` (`transient` with strictly increasing `time_s`, `camera-orbit`, or `parameter-sweep`), freeze camera/pixels/range (unless `allow_dynamic_range: true`), use fixed 256-colour palette for GIF (prefer PNG/MP4 for formal slides), and write `animation-receipt.json`.
- **Derived metrics**: compute via `scripts/post_calc.py` (`weighted-mean`, `weighted-integral`, `time-average`, `equiv-diameter`, `fft-spectrum`) so every metric carries `region`, `units`, `formula`, and inputs.
