# OMP Fluent

**An AI-native CFD workflow platform for Ansys Fluent 2024 R2 (v242).**

[中文说明](README.zh-CN.md) · [3-Step AI-Driven Setup](docs/getting-started/README.md) · [20 Copy-Paste Prompts](docs/prompts/README.md) · [Isolated Demos](demo/README.md) · [FreeCAD Fluid-Domain Workflow](docs/ai/freecad-geometry.md)

OMP Fluent enables AI agents to plan, mesh, solve, verify, and plot Ansys Fluent simulations through a **29-tool flat, 100% annotation-pure layered MCP server**, backed by a **SQLite RunStore**, **Saga compensating transactions**, **host-frozen physical spec prechecks**, a **progressive Markdown+YAML memory & Pitfall Replay Flywheel**, and **dual PyVista/ParaView offline figure rendering**.

---

## What you can ask AI right away

> *"Use `fluent-sim-flow` to run a steady internal CFD simulation on my promoted STEP geometry. Compute dimensionless operating scales first, propose a Permission Grant, pick the right meshing method, run every solver mutation through Saga `dry_run` + `apply`, verify mass conservation and wall $y^+$, and generate a publication-ready composite figure with `figure_manifest.json`."*

## Core Capabilities

- **Fluent 24.2 SP0 Adaptation & Honest 4-Axis Profile**: Distinguishes `official_support` (`unsupported-below-sp05`) from host-verified `runtime_compatibility`, `api_parity`, and `mcp_parity` via `omp-fluent profile generate|verify` (license readiness governed strictly by functional `PROBE_PASS` — no `HashMismatch` blocking gate).
- **L0–L5 Layered 29-Tool MCP (`omp-pyfluent-mcp`)**: Stable `tools/list`, pure `readOnlyHint`/`destructiveHint` annotations, per-`(session_id, run_id)` layer enforcement, compatible with **OMP, WorkBuddy, Doubao (豆包), Antigravity, Claude Code, and VS Code** MCP clients, and out-of-band CLI confirmation for `Permission Grant` activation and `Physical PASS`.
- **Single Unified Core Wheel (`omp-fluent-mcp`)**: No `standard/strict` or `core/full` product forks. Optional extras (`[fluent]`, `[figures]`, `[dpf]`, `[workbench]`, `[all]`) and external adapters (`pvpython`, `freecadcmd`, `gmsh`) degrade honestly to `unavailable`.
- **Immutable `projects/<slug>/` + Safe Checkpoint Cleanup**: Read-only `inputs/`, double-signoff `work/geometry/` → `promote-geometry`, Run DAG `--from-parent` lineage, and `cleanup-run` that re-verifies live `solve/final/` SHA-256 and never touches `.evidence/state.db*`.
- **Progressive `memory/` + Pitfall Replay Flywheel**: Dynamic L0/L1/L2 recall over 38 canonical Markdown+YAML cards (including 28 Fluent 24.2 SP0 pitfalls), `user/*` and `project/<slug>/*` overlays with explicit `overrides`, and quarantined `memory/candidates/` distillation.
- **3 Orthogonal Meshing Methods**: `fluent-watertight-polyhexcore` (default), `gmsh-hxt-bl-poly` (offline open-source + mandatory Fluent polyhedra ingest, AGPLv3 notice), and `external-mesh-import`.
- **Dual-Backend Publication Figures & Deterministic QC**: 7 single types, 9 universal composite templates, PyVista + ParaView `pvpython --batch`, ROI non-blank detection, text bbox collision detection, shared colorbar verification, and `figure_manifest.json`.
- **Lightweight 3-Role Multi-Model Review**: Risk-tiered routing (`cfd-planner` Gemini / `cfd-runner` DeepSeek / `cfd-reviewer` GPT, freely editable in `.omp/config.yml`).

## 3-Minute Zero-License Quickstart

No Ansys Fluent installation or license is required to verify the platform and run all 6 Tier A offline demos:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m omp_fluent_mcp.cli doctor --json
.\.venv\Scripts\python.exe demo\run_tier_a.py
.\.venv\Scripts\python.exe scripts\check_all.py --group all
```

For step-by-step AI-assisted installation (Project Config → OMP Agent → Model Connection), follow [docs/getting-started/README.md](docs/getting-started/README.md).

## Architecture & Governance

- [Tool Surface Contract (29 Tools)](docs/architecture/tool-surface-contract.md)
- [Storage & Saga Compensating Transactions](docs/architecture/storage-and-saga.md)
- [Threat Model & Security Boundaries](docs/architecture/threat-model.md)
- [Multi-Model Review & Control Boundary](docs/ai/multi-model-review.md)
- [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Changelog](CHANGELOG.md)
