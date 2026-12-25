<div align="center">

# OMP Fluent

**AI-native CFD engineering workflow platform for Ansys Fluent 2024 R2 (v242)**

*Hand drawings, operating points, and engineering questions to an AI assistant—let it handle model audits, meshing gates, controlled solving, independent verification, and publication-ready figures while you stay in control of every decision.*

[![Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml) [![Python](https://img.shields.io/badge/Python-3.12–3.14-3776AB)](pyproject.toml) [![Fluent](https://img.shields.io/badge/Fluent-24.2%20SP0-DF9822)](docs/getting-started/03-live-fluent-setup.md) [![MIT](https://img.shields.io/badge/License-MIT-19866F)](LICENSE)

[**简体中文首页**](README.zh-CN.md) · [**Installation Guide**](docs/getting-started/README.md) · [**Usage Guide**](docs/usage/README.md) · [**General Prompt Library**](docs/prompts/README.md) · [**Memory Library**](memory/README.md) · [**Demo Showcase**](demo/README.md) · [**Skills**](docs/skills/README.md)

<br/>

<img src="docs/assets/omp-fluent-demo.gif" width="100%" alt="A steady Fluent 24.2 SP0 solution in a T-junction: the polyhedral mesh gives way to water mass fraction, then a moving plane reveals how the cross section mixes downstream." />

<sub><em>One steady Fluent 24.2 SP0 solution (21,447 polyhedral cells). The white line moves through space, not time; display smoothing never alters raw conservation or uniformity statistics. <a href="demo/README.md#mixing">Static view & data notes</a></em></sub>

</div>

## Overview & Technical Roadmap

**OMP Fluent** lets an AI assistant orchestrate **Ansys Fluent 2024 R2 (24.2.0 SP0)** workflows through natural-language prompts—without asking engineers to hand-code PyFluent scripts or TUI commands—while enforcing strict engineering rigor, out-of-band human approval, and reproducible evidence trails.

### Core Capabilities

- **Physics Sizing & Frozen Specs**: Estimates flow speed, $Re$, $Ma$, and first-layer height $h_0$, archives original inputs with SHA-256 hashes, and freezes `CaseSpecIR v2` (single-fluid steady, with `omp-fluent upgrade-spec` bridge to v3) or `schema_version == 3` (multi-region CHT/conduction, `piecewise-linear` properties, Boussinesq buoyancy + gravity, native porous media, and deterministic compiled UDF with `qualify` + `udf` out-of-band `oob-tty`/`oob-hmac-token` approval) before execution.
- **Fluid-Domain Prep & 3 Orthogonal Meshing Routes**: Supports FreeCAD fluid-domain extraction with AST allowlist validation (`omp-fluent check-cad`) and dual sign-off, STEP mixed-unit / open-shell audits, and selects among Fluent Watertight, Gmsh-to-Polyhedral, and external SI mesh import under hard quality gates.
- **Controlled Solving & Isolated Worker**: Previews compiled operations (`dry_run`), requires out-of-band human `Permission Grant` approval (single Run or batch `omp-fluent grant approve-study`, with `OMP_FLUENT_STRICT_OOB=1` / `config --require-tty`), runs jobs via progress-leased multi-slot Workers (`OMP_FLUENT_MAX_SLOTS`), and enforces bounded vector-residual recovery on log-space divergence.
- **Zero-License Offline Auditing & Publication Figures**: Inspects third-party `.cas.h5`/`.dat.h5` pairs via zone-scoped lazy HDF5 slicing without a Fluent license, audits Run integrity & tamper-evident event chains (`omp-fluent audit-run`), runs multi-grid GCI, multi-round RBF+Maximin DoE, AI trajectory benchmarks (`omp-fluent eval-benchmark`), and exports journal-ready PDF/PNG figures (plus isolated `explore-*` recipes and ParaView offscreen batch rendering).

### Architecture Highlights

New monitored steady runs use equation-specific Fluent defaults, signed flux balances and rolling windows for pressure drop, outlet temperature or species fractions. [How stopping decisions work](docs/usage/convergence.md) · [Offline replay](demo/convergence-replay.md) · [How plateau, oscillation and false convergence warnings trigger memory lookup](demo/convergence-diagnostics.md)

1. **L0–L5 Layered MCP Surface (29 Annotation-Pure Tools)**: Separates read-only inspection from state-mutating actions across `env → frame → mesh → solve → post → deliver`.
2. **SQLite RunStore & Saga Transactions**: Persists every run snapshot, checkpoint, and transaction state; freezes writes automatically on `unknown-interrupted`.
3. **Engineering memory across six stages**. Environment checks, run creation and stage changes return relevant summaries from 68 public cards and scoped user or project rules. Local hybrid retrieval combines lexical matching with sparse vectors. Diagnostics surface relevant pitfalls. Reports distinguish recommendations from declared decisions and quarantine evidence-backed recovery lessons for human review. [Compare flow-only and tracer runs](demo/memory-recall.md).
4. **Honest Evidence & Human Sign-Off**: Automated checks stop at `EVIDENCE-COMPLETE` and report missing metrics as `UNKNOWN`; final `Physical PASS` always stays with the human engineer.

## Six Documentation Pillars

| Section | What You Will Find | Link |
| --- | --- | --- |
| **1. Installation Guide** | Prompt-driven 3-step setup: isolated environment + 6 offline checks, MCP client connection, and live Fluent 24.2 SP0 workstation verification. | [Open Installation Guide →](docs/getting-started/README.md) |
| **2. Usage Guide** | End-to-end natural-language workflow: scoping & freezing specs, out-of-band approval & background solving, verification, recovery, and figure delivery. | [Open Usage Guide →](docs/usage/README.md) |
| **3. General Prompt Library** | Full-workflow engineering prompts organized by stage, **headlined by the complete Industrial Chimney Flow & Tracer-Gas Dilution Simulation Prompt** (demo prompts kept separate). | [Open Prompt Library →](docs/prompts/README.md) |
| **4. Memory Library** | All **68 canonical memory cards** (33 guides/rules + 35 Fluent 24.2 SP0 pitfall cards), including [mesh quality checks before solving](memory/contracts/mesh-to-solve.md). | [Open Memory Library →](memory/README.md) |
| **5. Demo Showcase** | Offline Tier A suite, zero-solve study preview, live Tier B benchmarks, publication figure samples, and **all demo-specific prompts**. | [Open Demo Showcase →](demo/README.md) |
| **6. Skills** | Detailed guides and prompt triggers for `fluent-sim-flow`, `fluent-data-offline`, `journal-figure`, and `ansys-license-recovery`. | [Open Skills Hub →](docs/skills/README.md) |

<a id="quick-start"></a>
## Quick Start (Zero-License, Prompt-Driven)

Open a dedicated project folder in an AI assistant that supports local files and stdio MCP tools, and paste:

```text
Set up https://github.com/1liuyue/omp-fluent-mcp-skills for me.
Inspect the existing installation first. Use an isolated environment and preserve my files.
Run the six offline examples and show me one bad input that was correctly rejected.
With my approval, connect this assistant to the local tools for just my project folder.
Verify the connection with a real tool call. Tell me what works and what is missing.
Do not start Fluent or change license settings.
```

<a id="figures"></a>
## Publication-Ready Figure Preview

![Outlet water mass fraction on three grids and at a different load](docs/assets/outlet-comparison.png)

<sub><em>Four-panel outlet H₂O mass fraction comparison on a shared color scale (180 mm double-column, 8 pt embedded font, 600 dpi). <a href="docs/assets/outlet-comparison.pdf">Vector PDF</a> · <a href="docs/assets/outlet-comparison-cell.pdf">Raw cell-value comparison</a> · <a href="docs/skills/journal-figure.md">journal-figure skill guide</a></em></sub>

## Technical Reference

[MCP Contract](docs/architecture/tool-surface-contract.md) · [Storage & Saga](docs/architecture/storage-and-saga.md) · [Threat Model](docs/architecture/threat-model.md) · [FreeCAD Modeling](docs/ai/freecad-geometry.md) · [Independent Review](docs/ai/multi-model-review.md) · [Glossary](GLOSSARY.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [Citation](CITATION.cff)
