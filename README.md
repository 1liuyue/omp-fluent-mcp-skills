<div align="center">

# OMP Fluent

**Plan a CFD study with an AI assistant. Run it in Ansys Fluent. Check the saved solution independently.**

[![Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml) [![Python](https://img.shields.io/badge/Python-3.12–3.14-3776AB)](pyproject.toml) [![Fluent](https://img.shields.io/badge/Fluent-24.2%20SP0-DF9822)](docs/getting-started/README.md#live) [![MIT](https://img.shields.io/badge/License-MIT-19866F)](LICENSE)

[**简体中文**](README.zh-CN.md) · [Quick start](#quick-start) · [Connect an assistant](#connect-an-assistant) · [Prompt library 中文](docs/prompts/README.md) · [Examples](demo/README.md)

<img src="docs/assets/omp-fluent-demo.gif" width="100%" alt="A steady Fluent solution in a T-junction: the mesh gives way to water mass fraction, then a moving plane reveals how the cross section changes downstream." />

<sub>One steady solution, 21,447 cells. The white line moves through space, not time. Interpolation is for display only. [Static view and data notes](demo/README.md#mixing)</sub>

</div>

## What do you have?

| Starting point | First task | Needs a Fluent license? |
| --- | --- | --- |
| Just a laptop | [Run six offline examples](#quick-start) | No |
| A saved Case/Data pair or a Run folder | [Check fields, hashes and missing evidence](docs/prompts/README.md#offline) | No |
| A drawing or assembly | [Identify the fluid domain, units and ports](docs/prompts/README.md#geometry) | No |
| A STEP file or mesh | [Pressure loss](docs/prompts/README.md#solve) · [Mixing](docs/prompts/README.md#mixing) · [Heating](docs/prompts/README.md#thermal) | Planning: no. Fluent meshing, conversion or solving: yes |
| A Fluent workstation | [Qualify a fresh public case](#first-live-run) | Yes |
| A monitored baseline | [Compare grids, operating points or models](#compare-designs) | Preview and replay: no. New solves: yes |

The CLI works without an AI account. The optional MCP server exposes 29 tools to an assistant. **You approve writes for a specific Run outside the chat.** The assistant can propose changes and assemble evidence, not sign off the physics.

## Quick start

Use a Git checkout and Python 3.12 (the CI version). No Ansys installation, GPU, model key or MCP client is required. If you already have the checkout, start in its root and skip the first two lines. Reuse an existing compatible virtual environment rather than replacing it.

**Windows · PowerShell**

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\omp-fluent.exe doctor --json
.\.venv\Scripts\python.exe demo/run_tier_a.py
```

<details>
<summary>Linux / macOS · offline commands</summary>

```bash
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
python3.12 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/omp-fluent doctor --json
.venv/bin/python demo/run_tier_a.py
```

</details>

Look for **`status: ok` and `case_count: 6`**. Open `demo/.runs/tier-a/tier_a_summary.json`. Some examples deliberately reject bad inputs, such as negative cell volumes. `doctor` can report `DEGRADED` without Fluent; the demo does not solve a flow. To reproduce the [CI gate](.github/workflows/guardrails.yml), run `.\.venv\Scripts\python.exe scripts/verify_release_gates.py --suite A`.

<a id="connect-an-assistant"></a>
## Connect an assistant

Use a client that supports local **stdio MCP**. Merge just this entry, replacing both example paths. Start the server from the repository root so it finds the same host profile as the CLI. Limit data access to a trusted, existing workspace.

```json
{
  "mcpServers": {
    "omp-fluent": {
      "command": "D:/CFD/omp-fluent-mcp-skills/.venv/Scripts/python.exe",
      "args": ["-m", "pyfluent_mcp_compat.server"],
      "env": {"OMP_FLUENT_ALLOWED_ROOTS": "D:/CFD/projects"}
    }
  }
}
```

VS Code uses `servers` and `type: "stdio"` instead. See the [client guide](docs/getting-started/README.md#connect). Refresh tools, then paste:

```text
Use omp-fluent in read-only mode. Do not start Fluent or change files.
Call env_probe(), then api_discover(path="simulation_spec").
Look up wall y+ with memory_query(mode="l1", stage="L2", query="y+").
Show the returned evidence, missing optional components and what can run offline.
```

<a id="first-live-run"></a>
## First live Run

The live target is **Fluent 2024 R2, 24.2.0 SP0**. Install the Python adapters below; pip does not install Ansys. For STEP inspection configure FreeCADCmd; add `meshing` for Gmsh. Its mesh generation is offline, but conversion to Fluent polyhedra is not.

```powershell
.\.venv\Scripts\python.exe -m pip install ".[fluent,figures]"
.\.venv\Scripts\python.exe demo/run_tier_b.py --dry-run
```

1. Check `AWP_ROOT242`, the actual Build ID, [host profile and license checkout](docs/getting-started/README.md#live). A dependency probe is not a license test.
2. Follow the [public B01/B02 walkthrough](demo/README.md#live). `--prepare` creates two isolated Runs and proposes grants; it does not solve. Review the scope and approve each Run in your own terminal. `--live` uses a fresh approved Run.
3. Check `solve/qualification.json` and `solve/final/reload-receipt.json`. A completed job is not proof of convergence. Check residuals, conservation, monitored targets and the reloaded settings. `EVIDENCE-COMPLETE` is not `Physical PASS`.

For your own project, start with an engineering question. The [scenario library (中文)](docs/prompts/README.md) covers geometry, pressure loss, species mixing, heat balance, instrument placement, independent review, restart, grid verification and screening. Here is a planning request for the mixing case:

```text
I need to choose a sampling station in a T-junction. Inspect [mesh path] and [inlet table].
The main flow is along +x. Compare sections at [x coordinates and units], normal to +x.
Verify coordinate units, port areas, fluid properties, species order and mass fractions.
Calculate the expected fully mixed concentration from the two inlet mass flows, not the
arithmetic mean of the inlet concentrations. Flag missing densities or incompatible units.

At each station I need the forward mass-flux-weighted mean and standard deviation of
[species] mass fraction, reverse flow, and the bias of a centerline sample. Find the first
station where the coefficient of variation is below [limit] and stays below it downstream.
If the mean approaches zero, report that the relative metric is undefined.

Propose a steady v2 setup, mesh and wall treatment, equation and conservation limits,
checkpoint window and resource budget [cores, RAM, time, disk]. Separate what this host
can monitor online from what needs saved data. List assumptions and questions first.
Stop before creating a Run, requesting a grant or starting Fluent.
```

<a id="compare-designs"></a>
## Compare designs

A **project** holds registered inputs and settings. A **Run** freezes one execution. A **study** groups separately approved Runs and records the comparison rules. Start with a monitored steady v2 project. Adapt role names, units, limits and budgets before previewing a plan.

| Question | Read-only entry point | What to check |
| --- | --- | --- |
| Which points will run? | `study preview` · [grid family](demo/m4_study.json) / [Sobol screening](demo/m5_sampling.json) | Constraints and reserved core-seconds |
| Is a result stable? | `study report` | Independent checkpoint windows, mass and applicable energy/species balances |
| Is the outlet too close? | `study diagnose` → `study plan-experiments` → `study compare-sections` | Compare at the same physical stations, not two different outlets |
| Did the worker sustain the load? | `study endurance` | Active time and memory, separate from physical qualification |

See [execution and recovery](docs/getting-started/README.md#run), [study commands](docs/architecture/storage-and-saga.md) and the [four-point comparison](demo/README.md#study). A sensitivity result is not grid independence. A non-dominated sample is not an optimum.

## Reference

[Installation guide 中文](docs/getting-started/README.md) · [FreeCAD](docs/ai/freecad-geometry.md) · [Review roles](docs/ai/multi-model-review.md) · [Engineering memory](memory/README.md) · [MCP contract](docs/architecture/tool-surface-contract.md) · [Threat model](docs/architecture/threat-model.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [Citation](CITATION.cff)
