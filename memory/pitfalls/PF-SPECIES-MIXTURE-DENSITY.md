---
id: omp-public/pitfalls/PF-SPECIES-MIXTURE-DENSITY
aliases: [混合物密度, 混合密度模型]
kind: pitfall
title: PF-SPECIES-MIXTURE-DENSITY
stage:
- L3
tags:
- pitfall
- solver-species
- pyfluent
- v242-sp0
summary: With species-transport enabled in Fluent 24.2 SP0, mixture-template density.option
  cannot be set to 'constant' (use volume-weighted-mixing-law or ideal-gas); species
  names are read from boundary condition get_object_names() rather than species.names().
applies_to:
- v242-sp0
severity: warning
symptom_patterns:
- \(constant is_not_in \(incompressible-ideal-gas
- "'species_3' object has no attribute 'names'"
code_patterns:
- mixture\[.+\]\.density\.option\s*=\s*['"]constant['"]
- mixture\[.+\]\.species\.names\(
auto_action: use_volume_weighted_mixing_law
---

## Symptom

Two PyFluent / Fluent 24.2 SP0 errors appear when setting up a `species-transport` mixture:

1. Setting `mixture["mixture-template"].density.option = "constant"` raises `ValueError`:
   allowed values are `incompressible-ideal-gas`, `ideal-gas`, `volume-weighted-mixing-law`, etc. (`constant` applies only to individual constituent species, not the mixture template itself).
2. Calling `mixture["mixture-template"].species.names()` raises `AttributeError: 'species_3' object has no attribute 'names'`.

## Verified Fix

1. Set the mixture density law to `volume-weighted-mixing-law` (for constant-property isothermal mixing, disable energy afterwards if required by your model):
   ```python
   mix = solver.settings.setup.materials.mixture["mixture-template"]
   mix.density.option = "volume-weighted-mixing-law"
   solver.settings.setup.models.energy.enabled = False
   ```
2. Read active species names from an inlet boundary condition object:
   ```python
   sp_names = list(
       solver.settings.setup.boundary_conditions.velocity_inlet[inlet_name]
       .species.species_mass_fraction.get_object_names()
   )
   ```

*(Also note: on PyFluent 24.2+, prefer `dimension=2|3` over deprecated `version=`, and `solver.settings.*` over deprecated top-level `solver.setup` / `solver.file` / `solver.mesh`.)*
