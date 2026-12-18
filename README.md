# OMP Fluent MCP & Skills

[中文介绍](README.zh-CN.md) · [Install](INSTALL.md) · [Examples](demo/README.md) · [Copy a prompt](docs/prompts/README.md) · [Contribute](CONTRIBUTING.md)

Use an MCP client to inspect saved CFD results, plan a Fluent run and audit the evidence behind a conclusion. The offline path runs on Windows with Python 3.12. The live path targets Ansys Fluent 2024 R2 and needs a compatible local installation and license.

**Try it first.** A duct traverse gives 3.0 m/s if every probe counts equally and 2.5 m/s when weighted by ring area. A second test hides one residual. The workflow must stop at `UNKNOWN` even though the other metrics look good.

![Six offline checks via MCP stdio](docs/gallery/acceptance.gif)

## Run the acceptance suite

In PowerShell, from a fresh clone of [this repository](https://github.com/1liuyue/omp-fluent-mcp-skills), run

```powershell
py -3.12 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -e ".\packages\omp-fluent-mcp"
& $py demo\verify.py --server toolkit --record
```

Expect six records, two intentional `UNKNOWN` results and exit code 0. This exercises a real MCP subprocess with analytical references, a small finite-volume solution and synthetic telemetry. It never launches Fluent. [See the numerical checks and their limits](docs/gallery/README.md).

## Choose your route

| Goal | Start here | Check before proceeding |
| --- | --- | --- |
| No license or installation | `omp-cfd-toolkit-mcp`, [offline examples](skills/fluent-data-offline/references/workflow-examples.md) | Actual `tools/list` and input hashes |
| Review a saved case | `inspect_saved_case` with `metadata_only=true` on the compatibility service | Request surfaces and fields separately |
| Plan or continue a run | `cfd_preflight`, [workflow](docs/operations/workflow.md) | Readback, input identity, stopping criteria and authorization |
| Investigate convergence | `cfd_audit_run` and [demo cases](demo/cases) | Fresh monitors, residuals and conservation |
| Prepare figures | Install `[figures]` and follow [journal-figure](skills/journal-figure/SKILL.md) | Units, shared range, panel review and acceptance |

Use `omp-fluent mcp-config --client codex --server toolkit` for a TOML snippet. Claude, Antigravity and VS Code JSON examples are in [INSTALL.md](INSTALL.md). Skills are optional and can be installed independently.

## How the pieces fit

```mermaid
flowchart TD
    Client["MCP client + optional skills"] --> Discovery["Discover visible tools"]
    Discovery --> Offline["Offline toolkit"]
    Discovery --> Live["PyFluent compatibility service"]
    Offline --> Evidence["Checks and evidence"]
    Live --> Plan["Review changes and budget"]
    Plan -->|Authorized transaction| Solver["Fluent + checkpoint"]
    Solver -->|Readback| Evidence
    Solver -->|Failure| Recovery["Restore and inspect"]
    Recovery --> Plan
    Evidence --> Review["Named human review"]
```

[Server package](packages/omp-fluent-mcp) · [Skill packs](skills) · [Performance](benchmarks/README.md) · [Compatibility](docs/compatibility.md) · [FAQ](docs/faq.md) · [Roadmap](ROADMAP.md) · [Changes](CHANGELOG.md)

Machine checks can establish `EVIDENCE-COMPLETE`. Physical approval requires a named reviewer. Keep private cases, credentials and generated profiles out of Git. Independent MIT project. Ansys software and licenses are supplied separately.
