---
name: journal-figure
description: Create, compose, or audit publication-ready scientific and CFD figures using omp-fluent-mcp[figures]. Use for Figure Contracts, publisher/thesis presets, CFD archetype selection, colormaps and layout, 3D rendering, pre-submission 4-Pass audits, graphical abstracts, and manuscript batch checks.
---

# Journal Figure Standards & 4-Pass Audit

Build truthful, colorblind-safe figures sized to the exact target column width before submission. Read [journal-standards.md](references/journal-standards.md) for publisher specifications, archetype patterns, 3D rendering rules, the 4-Pass checklist, and the §9 acceptance checklist. Start from the declarative JSON template for the chosen archetype under `templates/`.

> Requires optional visualization dependencies installed with `pip install "omp-fluent-mcp[figures]"`.

## Non-Negotiable Workflow

1. **Sign a Figure Contract and choose an archetype**
   - Freeze the scientific claim, `journal_preset` (e.g. `nature-1col`, `nature-2col`, `elsevier-2col`, `asme-2col`, `thesis-cn`), `print_inches`, `archetype`, coordinate basis, colormap/field semantics, and output formats.
   - **Complete when:** every contract field is declared and the matching archetype template from `templates/` is selected.

2. **Apply colormap, layout and metrology semantics**
   - Follow `journal-standards.md` §2/§4 for perceptually uniform colormaps (`viridis`, `cividis`, `plasma`, `RdBu_r`), zero-centered or log/symlog norms, discrete readability, SI units, uncertainty bands, and publisher font/line floors.
   - **Complete when:** the recipe declares colormap, scale, discrete levels, units, uncertainty basis, and publisher geometry.

3. **Render bare assets and compose the figure**
   - Render 3D oblique/wall/stack assets offline via MCP `render_case_figure` (`show_scalar_bar: false` for bare 3D panels mounted inside a composite figure), then compose and audit via MCP `cfd_audit_figure` (`action="compose_publication_figure"` or `action="render_figure_suite"`).
   - **Complete when:** all required 3D assets and `.npz` slices exist and the composed figure matches the chosen archetype without touching source case/data files (`source_flowfield_untouched=true`).

4. **Run 4-Pass audit, vision critique, and §9 acceptance**
   - Run MCP `cfd_audit_figure` (`audit_figure_vision` + publisher DPI/BBox/PDF-size/CVD audit) and inspect native-DPI crops at 100% against [§9](references/journal-standards.md#9-acceptance-checklist-judgement-recorded-before-submission).
   - Record per-figure non-`receipt-only` visual acceptance in `qa/acceptance.json` and confirm `submission_ready=true`.
   - **Complete when:** all automated audits and acceptance checks pass (`EVIDENCE-COMPLETE`); a named human approver is required for `PASS`.

## Tested requests and boundaries

Read [workflow examples](references/workflow-examples.md) for executable calls. Check the current tool schema and return UNKNOWN for missing evidence. A read-only request never authorizes a live write. Escalate out-of-scope operations instead of silently changing modes.
