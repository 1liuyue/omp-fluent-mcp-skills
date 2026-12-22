<div align="center">

# OMP Fluent

**Plan a CFD study with an AI assistant. Run it in Ansys Fluent. Check the saved solution independently.**

[![Guardrails](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml/badge.svg)](https://github.com/1liuyue/omp-fluent-mcp-skills/actions/workflows/guardrails.yml) [![Python](https://img.shields.io/badge/Python-3.12–3.14-3776AB)](pyproject.toml) [![Fluent](https://img.shields.io/badge/Fluent-24.2%20SP0-DF9822)](docs/getting-started/README.md#live) [![MIT](https://img.shields.io/badge/License-MIT-19866F)](LICENSE)

[**简体中文**](README.zh-CN.md) · [Set up with AI](#quick-start) · [Run a simulation](#first-live-run) · [Prepare figures](#figures) · [Prompt library 中文](docs/prompts/README.md) · [Examples](demo/README.md)

<img src="docs/assets/omp-fluent-demo.gif" width="100%" alt="A steady Fluent solution in a T-junction: the mesh gives way to water mass fraction, then a moving plane reveals how the cross section changes downstream." />

<sub>One steady solution, 21,447 cells. The white line moves through space, not time. Interpolation is for display only. [Static view and data notes](demo/README.md#mixing)</sub>

</div>

## What would you like to find out?

| Ask your assistant | Provide | Expect |
| --- | --- | --- |
| [Will the fan have enough pressure head?](docs/prompts/README.md#solve) | A fluid volume, port drawing and operating point | Mesh checks, pressure difference, remaining margin |
| [Did the model retain the small gaps?](docs/prompts/README.md#geometry) | Drawings or an assembly | Dimension checks and a fluid-domain draft for review |
| [Where can I place a sampling probe?](docs/prompts/README.md#mixing) | Inlet flows, species and sampling stations | Section statistics and sampling bias |
| [Does the heat input explain the temperature rise?](docs/prompts/README.md#thermal) | A mesh and thermal conditions | A hand estimate and a heat balance |
| [Which claims can I reproduce?](docs/prompts/README.md#offline) | Saved Case/Data files or a Run folder | Recomputed quantities and missing evidence |
| [Can I continue an interrupted calculation?](docs/prompts/README.md#resume) | The existing Run folder | Last verified state, recovery options and budget |
| [Does the difference survive grid refinement?](#compare-designs) | A monitored baseline | Comparisons across grids or operating points |

<a id="connect-an-assistant"></a>
## Quick start

Open a dedicated project folder in an assistant that can run local tasks, work with files and connect to local MCP tools. Paste this request.

```text
Set up https://github.com/1liuyue/omp-fluent-mcp-skills for me.
Inspect the existing installation first. Use an isolated environment and preserve my files.
Run the six offline examples and show me one bad input that was correctly rejected.
With my approval, connect this assistant to the local tools for just my project folder.
Verify the connection with a real tool call. Tell me what works and what is missing.
Do not start Fluent or change license settings.
```

The examples check the workflow without a Fluent license. You can also inspect saved results offline. Live solves target **Fluent 2024 R2 (24.2.0 SP0) on Windows** with a working license and verified steady, pressure-based, single-fluid settings. [Technical setup and troubleshooting](docs/getting-started/README.md) covers manual installation, client settings and recovery.

<a id="first-live-run"></a>
## Run a simulation from start to finish

Replace the brackets with your files and limits. Write “unknown” for missing information. If you have no model, try the [public heated-channel walkthrough in Chinese](docs/prompts/README.md#walkthrough).

```text
Use OMP Fluent to check whether a new bend fits my fan pressure budget.
Use [fluid STEP], [drawing with units and port locations] and [operating conditions].
Compare inlet minus outlet area-averaged static pressure against [limit in Pa].
Stay within [time, memory and disk budget].

First verify the inputs, estimate the flow speed and check what this workstation can run.
Show me assumptions, open questions, mesh strategy, stopping criteria and planned figures.
Wait for me to confirm the plan. Register the inputs and prepare a fresh Run.
Explain each approval I need to give, its scope and cost. Verify it before proceeding.

Check mesh quality before solving. Track residuals, mass balance and pressure stability.
On interruption preserve the last verified state. Reload the saved result and independently
compute the pressure difference at the agreed ports. Report the remaining margin and
whether uncertainty could change the decision. Include a table, available field plots,
the stop reason, evidence and report links. Leave physical sign-off to me.
```

**You approve each Run outside the chat.** Have the assistant prepare the [approval step](docs/getting-started/README.md#approval) for your terminal. Check the Run, actions and budget before approving it yourself. Keep credentials and approval tokens out of chat. A completed solve still needs numerical checks and engineering review.

<a id="figures"></a>
## Prepare figures from saved results

![Outlet water mass fraction on three grids and at a different load](docs/assets/outlet-comparison.png)

All four maps use the same smoothing length. Compare the [original face values](docs/assets/outlet-comparison-cell.pdf) when checking local extrema. Panels (b) and (d) isolate the change in inlet speeds.

```text
Use journal-figure on [Run or study folder] to illustrate [question]. Do not solve again.
Check [author guidelines] against the available data and planned plots. Use the final
column width. Smooth continuous fields at the same physical scale across panels.
Use a common color scale, report the smoothing method and use original values for statistics.
Check text, units, ticks and grayscale legibility. Provide a PDF with selectable text,
a high-resolution PNG, caption and provenance. Flag substitutions or unverified requirements.
```

Open the sample PDFs for a [single-column temperature field](docs/assets/heated-channel.pdf), [section locations and mean speeds](docs/assets/velocity-sections.pdf) or [four outlet maps](docs/assets/outlet-comparison.pdf). Share the journal guidelines before starting a new Run to plan the data and print layout. See the [interpretation](demo/README.md#study) and [figure workflow](skills/journal-figure/SKILL.md).

<a id="compare-designs"></a>
## Compare designs

Ask the assistant to [plan a grid study](docs/prompts/README.md#study) or [screen operating points](docs/prompts/README.md#screening). Preview costs and constraints first. Each point needs independent approval. Keep incomplete and rejected points visible. Report sensitivity when grid convergence cannot be established.

## Reference

[Installation guide 中文](docs/getting-started/README.md) · [FreeCAD](docs/ai/freecad-geometry.md) · [Review roles](docs/ai/multi-model-review.md) · [Engineering memory](memory/README.md) · [MCP contract](docs/architecture/tool-surface-contract.md) · [Threat model](docs/architecture/threat-model.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [Citation](CITATION.cff)
