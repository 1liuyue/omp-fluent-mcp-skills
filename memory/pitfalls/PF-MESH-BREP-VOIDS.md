---
id: omp-public/pitfalls/PF-MESH-BREP-VOIDS
kind: pitfall
title: PF-MESH-BREP-VOIDS
stage:
- L2
- L3
tags:
- pitfall
- geometry
- meshing
- boundary-condition
summary: STEP geometry containing BREP_WITH_VOIDS internal cavities can produce 2-sided coupled walls that reject velocity/mass-flow inlet assignment.
applies_to:
- all
severity: major
symptom_patterns:
- BREP_WITH_VOIDS
- coupled wall
- two-sided wall
- cannot change zone type
code_patterns:
- BREP_WITH_VOIDS
- slit_face_zone
auto_action: verify_cavity_topology_and_slit_wall
---

## Symptom

When a STEP fluid domain contains internal cavities (`BREP_WITH_VOIDS`, e.g., recessed injection ports or embedded solid voids), Fluent Meshing may generate fluid cells inside the cavity or a 2-sided coupled wall (`wall` + `wall-shadow`) on the interface, causing solver boundary conversion to `velocity-inlet` / `mass-flow-inlet` to fail or behave unexpectedly.

## Verified Fix

1. Run `geometry_audit` (`audit_step_file`) before meshing to detect `BREP_WITH_VOIDS` early.
2. Confirm whether the internal cavity should be excluded during volume meshing (capped/dead zone) or explicitly converted in Solver from fluid to `solid` and separated via `slit_face_zone` before assigning an inlet boundary condition.
