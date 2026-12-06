---
name: fluent-data-offline
description: Extract, inspect, reduce, or inject Fluent field and offline case/data assets. Use for FieldData vs SolutionVariableData (SVAR) routing, functional Reductions, zero-license CaseFile/DataFile/FileSession reads, ExpressionBuilder static expressions, CaseSnapshot transfer, PrePost read-only sessions, and VariableCatalog/Quantity unit safety.
---

# Fluent Data & Offline Workflows

Use this skill whenever a task focuses on **reading, reducing, comparing, transferring, or injecting Fluent data** without requiring full simulation-lifecycle ceremony. For formal solves, setup/mesh mutations, or full 5-phase evidence gates, pair with `fluent-sim-flow`.

## Core Routing Rules

1. **Cheapest route first**: zero-license `CaseFile` + `DataFile` (milliseconds, includes `rp_vars`, `config_vars`, parameters, `flow-time`, multiphase & cell/face variable lists) → `FileSession` → live `PrePost` read-only session → full Solver session.
2. **Physical read-only lock**: when a live Fluent session is needed purely for inspection or post-processing, prefer `PrePost` mode (`FluentMode.PRE_POST`) so iteration and solver mutation are physically blocked.
3. **Canonical field & unit discipline**:
   - Prefer `ansys.units.variable_descriptor.VariableCatalog` across `FieldData`, `Reduction`, `SolutionVariableData`, and `ReportDefinitions` instead of ad-hoc string aliases.
   - Use `state_with_units()`, `as_quantity()`, and `ansys.units.Quantity` (or `(value, unit)` tuples) for unit-safe reads/writes; never mix TUI session units with Settings SI units without explicit conversion.
4. **FieldData vs SolutionVariableData (SVAR)**:
   - Use `FieldData` (`new_batch()` + `flatten_connectivity=True`) for read-only surface post-processing and zero-copy VTK/PyVista mesh construction.
   - Use `SolutionVariableData` (`get_data` / `set_data`) only for zone-level NumPy arrays or authorized custom initial-field / surrogate hot-start injection; always checkpoint first and read back to confirm `max_abs_diff == 0`.
5. **Offline expression & snapshot transfer**:
   - Build named/reduction expressions with `ExpressionBuilder` + `VariableCatalog` offline before sending to a live solver.
   - Use `CaseSnapshot.from_session(src).apply_to(*targets, include_mesh=False)` for zone-checked multi-grid GCI setup replication (note: `CaseSnapshot` does not transfer `.dat.h5` solution fields).

## Reference

Read [references/data-and-offline.md](references/data-and-offline.md) for exact PyFluent API patterns, `Reduction` operator boundaries, and zero-license reader capabilities.
