# Offline Visualization & Visual QC

Render contours, vectors, meshes, and multi-plane stacks from `.cas.h5`/`.dat.h5` without a Fluent license via `render_case_figure` (requires `omp-fluent-mcp[figures]`). For publication multi-panel composition and journal 4-Pass audits, pair with the `journal-figure` skill and `cfd_audit_figure`.

## Renderer Split
- **PyVista (`render_case_figure`)**: 3D oblique views, 3D walls, and multi-plane `stack` renders. Pass a prior `manifest` path to tweak camera/zoom/colormap/range on cached `.npz` files without re-reading case/data.
- **Matplotlib (`cfd_audit_figure` / `render_xy_plot`)**: 2D planar contours, vectors, streamlines, XY curves, and multi-panel publication figures.
- **Live Fluent session**: required only when creating new internal planes/iso-surfaces, evaluating Scheme units, or capturing solver-native graphics. Never label an offline figure as solver-native.

## Colormap & Rendering Discipline
- **Allowed colormaps**: perceptually uniform sequential (`viridis`, `cividis`, `plasma`, `batlow`) or zero-centered diverging (`RdBu_r`, `coolwarm` with `center_zero=true`).
- **Banned colormaps**: `jet`, `rainbow`, `hsv`, `gist_rainbow`, `fluent`, `fluent_rainbow` (rejected automatically). Reserve `turbo` for exploratory slides only.
- **Smooth contours**: keep `smooth=true` (area-weighted nodal interpolation, `lighting=False`) for visual contours while raw cell `distribution` statistics stay untouched; set `smooth=false` only when diagnosing mesh facets.
- **Shared scales**: set `"range": "shared"` (or explicit `[min, max]`) across comparison panels sharing `(kind, field, unit)`. Keep 5–7 clean colorbar ticks with SI units.
- **Seam welding**: weld duplicate cut-plane seam vertices before nodal averaging and outer-outline extraction so interior black seam boxes do not appear.
- **2D vectors**: use `angles="xy"`, `scale_units="xy"`, `pivot="mid"`, Poisson-disk thinning (`spatial_stride`), frozen `scale` with `quiverkey`, and verify arrow sign consistency against streamlines/quadrant means.

## Resolution & Adversarial Visual Checklist
- Measure **effective DPI** at placed page width (`pixel_width / print_inches`), targeting **>= 600 DPI** for continuous-tone/mixed figures (or vector PDF/SVG for line plots). Never upsample and claim re-rendered.
- `render_case_figure` records measured `distribution` statistics (`finite_count`, `non_finite_count`, `data_range`, quantiles, clipped fractions); missing records stay `UNTESTED`, never zero.
- **Always open and visually inspect rendered images** before delivery:
  1. No blank, clipped, or flat-color frames.
  2. Colorbar range, ticks, and SI units match the plotted variable and comparison panels.
  3. Vector directions agree with flow physics (check opposite sectors and inverted axes) with zero wall overhang.
  4. Mesh figures omit field colorbars; `y+` contours report both spatial extrema and area-weighted band fractions.
  5. Source `.cas.h5`/`.dat.h5` fingerprints remain untouched (`source_flowfield_untouched=true`).
