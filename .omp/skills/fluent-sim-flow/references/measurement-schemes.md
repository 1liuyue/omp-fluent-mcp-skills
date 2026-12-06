# Point and line measurement schemes

Use this reference when deriving measurement surfaces for a saved or live field. It owns the geometric definitions used by the project surface generator; it does not make a converged-solution claim.

A point or line value is not an area- or mass-weighted average. `get_field_data` returns a bounded sample and finite statistics only; use `compute_field_reduction` with a declared expression, location and weight for averages/integrals, and keep the raw sample as provenance rather than the reported metric.

## Definitions

- Declare the section, coordinate frame, bore radius, units and source case/data before calculating coordinates.
- Measure axial velocity (`Y Velocity` here) for pitot and ultrasonic line-average schemes. `Velocity Magnitude` is a different metric and cannot be substituted.
- The main measurement diameter passes through the section's maximum axial-velocity point. The secondary diameter is perpendicular to it.
- Compute the azimuth as `atan2(z, x)` in the section plane, and state the quadrant convention. Use exported nodes rather than a visual contour estimate.
- Check a robust hot-region azimuth (for example the top 1% nodes) and whether the peak lies near the wall. If the peak is a boundary artifact or two separated lobes compete, do not silently choose a diameter; record the ambiguity.

## Pitot points

For `m` points across a diameter, each semi-diameter has `m/2` points at

\[
\rho_i=\sqrt{\frac{2i-1}{m}},\qquad i=1\ldots m/2.
\]

Place them at

\[
(x,z)=\pm \rho_i R(\cos\varphi,\sin\varphi),\qquad y=y_0.
\]

The cross schemes combine points from the main and secondary diameters. Do not infer a main/secondary label from the display name alone: preserve the coordinates and azimuth that produced it.

## Inclined ultrasonic chords

For a chord azimuth `phi`, perpendicular offset `d`, radius `R`, inclination `theta`, and section `y0`:

\[
\ell=\sqrt{R^2-d^2},\quad
L=2\ell/\cos\theta,
\]
\[
p_0=(\ell u+dv,\ y_0-\ell\tan\theta),\qquad
p_1=(-\ell u+dv,\ y_0+\ell\tan\theta),
\]

where `u = (cos(phi), sin(phi))` and `v = (-sin(phi), cos(phi))`. The offset changes the chord, not just its label. At 45 degrees, `tan(theta)=1` and `L=2*sqrt(2)*ell`.

Use the declared Gauss-Jacobi positions and weights from the source table. Record each chord's offset, half-length, inclination, actual endpoints and point count. Do not use an angle-family label as the comparison key.

## Report and evidence

- Create one point or line and read it back before creating the family.
- For a point, `Vertex Average` is the point's interpolated field value. For a uniformly sampled rake, it is the unweighted arithmetic line average, not an exact path integral; state that approximation.
- A point outside the mesh, a blank report, missing units, or NaN/Inf is a failed measurement, not zero.
- Keep original solver reports under `raw/`; derived coordinates and computed flows belong under `derived/`.
- Record section area, nominal/effective radius, azimuth derivation, offsets, weights, point count, inclination and any label-mapping caveat with the result.
- `ITERATED_NOT_CONVERGED`, missing data and incomplete sampling remain visible in the handover. Geometry success does not imply solution convergence.

The generator `scripts/pitot_acoustic_surfaces.py` implements these formulas and can emit the coordinate CSV plus a JSON definition manifest. Its `--summary` mode is a preview only; it does not create surfaces or measure the field.
