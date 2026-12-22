<div align="center">

# OMP Fluent

**An AI-Native CFD Workflow Platform for Ansys Fluent 2024 R2 (v242)**

*From natural-language intent & 2D drawings to watertight fluid domains, multi-method meshing, Saga-protected solving, verified conservation, and publication-ready figures.*

[![CI Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Ansys Fluent 24.2](https://img.shields.io/badge/Ansys%20Fluent-24.2%20SP0-FFB71B)](docs/architecture/tool-surface-contract.md)
[![MCP 29 Tools](https://img.shields.io/badge/MCP%20Surface-29%20Pure%20Tools-0EA5E9)](docs/architecture/tool-surface-contract.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E)](LICENSE)

[**简体中文**](README.zh-CN.md) · [**3-Step AI Setup**](docs/getting-started/README.md) · [**29 Copy-Paste Prompts**](docs/prompts/README.md) · [**Offline Demos**](demo/README.md) · [**FreeCAD Workflow**](docs/ai/freecad-geometry.md)

<br/>

<img src="docs/assets/omp-fluent-demo.gif" alt="OMP Fluent v4.2 End-to-End Demo — Tier A Offline Gates, Fluent 24.2 SP0 Benchmarks (B01/B02), and Audited Scientific Figures (B03)" width="920"/>

<sub><em>End-to-end showcase built directly from real Tier A (6/6) &amp; Tier B (Ansys Fluent 24.2 SP0) run outputs — isolated in <code>demo/.runs/</code>.</em></sub>

</div>

---

## End-to-End Architecture at a Glance

```mermaid
flowchart LR
    A["2D Drawings / Prompt<br/>(FreeCAD Fluid Domain)"] -->|"Double Sign-off<br/>promote-geometry"| B["Immutable inputs/<br/>+ Frozen project.json"]
    B --> C["L0–L5 Layered MCP<br/>29 Annotation-Pure Tools"]
    M["Progressive memory/<br/>57 Cards · 35 Pitfalls"] <-->|"L0/L1/L2 Recall<br/>+ Flywheel"| C
    C --> D["3 Orthogonal Meshing<br/>Watertight · Gmsh · Import"]
    D --> E["Saga Transactions<br/>SQLite state.db + OOB Grant"]
    E --> F["Multi-Evidence Audit<br/>Conservation · y+ · GCI"]
    F --> G["PyVista / ParaView<br/>7 Single · 9 Composite + QC"]
```

---

## Just Tell Your AI

Compatible with **OMP, WorkBuddy, Doubao (豆包), Antigravity, Claude Code, and VS Code** MCP clients:

```text
Use fluent-sim-flow on my promoted STEP geometry to run a steady internal CFD simulation:
1. Estimate operating scales (Re, Ma, first-layer height h0) and recall relevant memory cards.
2. Propose a Permission Grant for my out-of-band approval, then pick the best meshing method.
3. Preview every Fluent change via Saga dry_run before applying; verify mass conservation and wall y+.
4. Render a shared-colorbar composite figure with figure_manifest.json and run deterministic QC.
```

---

## Why OMP Fluent?

| Dimension | Fragile Ad-Hoc Scripts | OMP Fluent (v4.2) |
| --- | --- | --- |
| **MCP Tool Surface** | Bloated 70+ tools or unsafe `run_code` | **29 flat, 100% annotation-pure tools** across L0–L5 with per-`(session_id, run_id)` layer gates |
| **State & Crash Safety** | Scattered JSON files; silent corruption on crash | **SQLite `state.db` single source of truth** + Saga compensating transactions (`unknown-interrupted` write freeze) |
| **Authorization Boundary** | AI can self-approve or overwrite inputs | Read-only `inputs/`, **out-of-band CLI** required for `Permission Grant` activation & `Physical PASS` |
| **Engineering Memory** | Re-hitting Fluent 24.2 TUI/Scheme quirks every chat | **57 canonical MD+YAML cards (35 v242-sp0 pitfalls)** + `user/*` / `project/*` overlays + Pitfall Replay Flywheel |
| **Meshing Flexibility** | Locked to one workflow | [Controlled 3D meshing](docs/architecture/storage-and-saga.md): `fluent-watertight-polyhexcore`, `gmsh-hxt-bl-poly` (offline generation, Fluent conversion), `external-mesh-import` |
| **Publication Figures** | Blank plots, clipped colorbars, overlapping labels | **PyVista + ParaView `pvpython --batch`**, 7 single + 9 composite templates, deterministic ROI / collision / colorbar QC |
| **Multi-Model Review** | Single model grades its own homework | **Risk-tiered 3-role routing** (`cfd-planner` / `cfd-runner` / `cfd-reviewer` in fresh heterogeneous context) |
| **Distribution** | Confusing mode forks | **Single unified wheel (`omp-fluent-mcp`)** with optional extras; missing external tools honestly report `unavailable` |

---

## 3-Minute Zero-License Quickstart

Try the entire offline workflow and run all **6 Tier A zero-license demos** without installing Ansys Fluent:

```powershell
# Use `python` instead of `py -3.12` if the Windows py launcher is unavailable in a restricted shell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[all,dev]"
.\.venv\Scripts\omp-fluent.exe doctor --json
.\.venv\Scripts\python.exe demo\run_tier_a.py
.\.venv\Scripts\python.exe scripts\verify_release_gates.py --suite A
```

> **Optional local software already installed outside `PATH`?** `doctor` checks `%APPDATA%\omp-fluent\config.toml` and `PATH` only. Register custom install locations (e.g., ParaView `pvpython.exe`, FreeCAD `freecadcmd.exe` which often bundles `gmsh.exe`) via:
> ```powershell
> .\.venv\Scripts\omp-fluent.exe config --ansys-root "<ANSYS v242>" --pvpython "<ParaView>\bin\pvpython.exe" --freecad-exe "<FreeCAD>\bin\freecadcmd.exe"
> ```
> See **[Software Detection & Update Instructions](docs/getting-started/01-project-config.md)** for full AI-guided scanning and safe upgrade procedures.

> **Not a programmer?** Follow our zero-code **[3-Step AI-Driven Setup Guide](docs/getting-started/README.md)** — just copy-paste the prompts to let your AI install Git/Python, configure the project, connect your client, and live-test your models.

---

## Explore Further

| Guide | What You'll Find |
| --- | --- |
| **[Getting Started (3 Steps)](docs/getting-started/README.md)** | Project config → OMP / WorkBuddy / Doubao MCP setup → 3-role model setup |
| **[29 Copy-Paste Prompts](docs/prompts/README.md)** | Ready-to-use templates with fill-in blanks (FreeCAD setup & modeling, solving, GCI, plotting, adding knowledge to `memory/`) |
| **[Isolated Demo Library](demo/README.md)** | 6 zero-license Tier A demos + 3 core Tier B Fluent validation benchmarks |
| **[FreeCAD Fluid-Domain Ecosystem](docs/ai/freecad-geometry.md)** | 2D drawings → fluid-domain CAD → `dimension-check.json` → AI+human double sign-off |
| **[Multi-Model Review](docs/ai/multi-model-review.md)** | Risk-tiered scheduling and honest OMP vs `omp_platform` control boundaries |

<details>
<summary><b>Architecture, Contracts & Governance (Click to Expand)</b></summary>

- [Layered 29-Tool MCP Contract](docs/architecture/tool-surface-contract.md) & [Dependency Graph](docs/architecture/tool-dependency-graph.json)
- [SQLite RunStore & Saga Compensating Transactions](docs/architecture/storage-and-saga.md)
- [Threat Model & Security Boundaries](docs/architecture/threat-model.md)
- [Progressive Engineering Memory (`memory/`)](memory/README.md)
- [Prompt Regression Benchmarks (`benchmarks/prompts/`)](benchmarks/prompts/README.md)
- [P8 Dual-Suite Acceptance Report](docs/rebuild/p8-acceptance-report.md)
- [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Changelog](CHANGELOG.md) · [Citation](CITATION.cff)

</details>
