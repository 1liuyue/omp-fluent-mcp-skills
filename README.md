# OMP Fluent

**An AI-native CFD workflow platform for Ansys Fluent 2024 R2 (v242).**

> Status: **P0 Baseline Initialized** (v4.2 clean-slate architecture blueprint). See [rebuild-v3-optimal-plan.md](docs/rebuild/rebuild-v3-optimal-plan.md) and [p0-baseline.md](docs/rebuild/p0-baseline.md).

- **Unified Distribution**: Single core wheel (`omp-fluent-mcp`) built on the official `mcp` SDK + `Pydantic v2`, with optional extras (`[fluent]`, `[figures]`, `[all]`) and runtime-probed external adapters (Fluent 24.2 SP0, DPF, Workbench, Gmsh, FreeCAD, ParaView `pvpython`).
- **Layered MCP Surface**: 29 flat, annotation-pure tools across `L0–L5` (`readOnlyHint` open across layers; mutations strictly gated by `(session_id, run_id)` layer + out-of-band `Permission Grant`).
- **Reliable Storage & Transactions**: SQLite `RunStore` (`.evidence/state.db`) + read-only JSON projections + Saga compensating transactions (`unknown-interrupted` on unverified crash/rollback).
- **Progressive Memory & Pitfall Flywheel**: GitHub-tracked Markdown + YAML Frontmatter cards (`memory/`), dynamic L0/L1/L2 recall, and human-promoted pitfall replay.

## Quick Static Check

```powershell
py -3.12 scripts/check_all.py --group static
git diff --check
```

中文说明见 [README.zh-CN.md](README.zh-CN.md)。
