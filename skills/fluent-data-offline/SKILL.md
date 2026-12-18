---
name: fluent-data-offline
description: Standalone Fluent field and offline case/data work on top of omp-fluent-mcp. Use to inspect, extract, reduce, compare, transfer, or inject data; route FieldData vs SolutionVariableData (SVAR); perform zero-license CaseFile/DataFile/FileSession reads, HDF5 species extraction, reductions, expressions, snapshots, PrePost inspection, and unit-safe reads/writes.
---

# Fluent Data & Offline Workflows

Use this skill for standalone data work. For full meshing/solving lifecycles or formal delivery sign-off, pair with `fluent-sim-flow`.

## Core Routing Rules

1. **Cheapest route first**: zero-license `inspect_saved_case` (`CaseFile` + `DataFile` / `FileSession`) → `PrePost` read-only live session → full Solver session (`get_field_data`, `compute_field_reduction`, `compute_flux_balance`).
2. **Physical read-only lock**: when a live Fluent session is needed purely for inspection or post-processing, prefer `PrePost` so iteration and setup mutation are physically blocked.
3. **Canonical field & unit discipline**:
   - Prefer `ansys.units.variable_descriptor.VariableCatalog` across `FieldData`, `Reduction`, `SolutionVariableData`, and `ReportDefinitions`.
   - Use `state_with_units()`, `as_quantity()`, and `ansys.units.Quantity` for unit-safe reads/writes; never mix TUI display units with Settings SI units without explicit conversion.
4. **FieldData vs SolutionVariableData (SVAR)**:
   - Use `FieldData` (`new_batch()` + `flatten_connectivity=True`) for read-only surface post-processing and VTK/PyVista rendering.
   - Use `SolutionVariableData` (`get_data` / `set_data`) for zone-level volumetric arrays or authorized field injection; always checkpoint first and read back to confirm `max_abs_diff == 0`.
5. **Offline HDF5, expressions & snapshots**:
   - For multi-species `SV_Y` arrays in `.dat.h5`, read directly via `h5py` (avoid `vtkFLUENTCFFReader` 2D array scrambling) and verify species column order from `Rampant Variables` first.
   - Build named/reduction expressions offline with `ExpressionBuilder`, and use `CaseSnapshot.from_session(src).apply_to(*targets, include_mesh=False)` for multi-grid setup replication.

## Reference

Read [references/data-and-offline.md](references/data-and-offline.md) for exact PyFluent API patterns, `Reduction` operator boundaries, and HDF5 CFF layout notes.

## Tested requests and boundaries

Read [workflow examples](references/workflow-examples.md) for executable calls. Check the current tool schema and return UNKNOWN for missing evidence. A read-only request never authorizes a live write. Escalate out-of-scope operations instead of silently changing modes.
