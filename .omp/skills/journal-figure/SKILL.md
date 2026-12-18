---
name: journal-figure
description: Create, compose, or audit publication-ready scientific and CFD figures. Use for Figure Contracts, publisher/thesis presets, CFD archetype selection, colormaps and layout, 3D rendering, pre-submission 4-Pass audits, graphical abstracts, and manuscript batch checks.
---

# Journal Figure Standards & 4-Pass Audit

Build truthful, accessible figures sized to the exact target column width before submission. Read [journal-standards.md](references/journal-standards.md) for publisher specifications, archetype patterns, 3D rendering rules, the 4-Pass checklist, specialized physics rules and the §9 acceptance checklist. Start from the declarative JSON template for the chosen archetype under `templates/`. Script paths below are relative to the repository root.

## Non-Negotiable Workflow

1. **Sign a Figure Contract and choose an archetype**
   - Freeze the scientific claim, `journal_preset`, `print_inches`, `archetype`, dimensionless coordinate basis, field/colormap semantics and deliverable formats in the run or recipe notes.
   - **Complete when:** every contract field is recorded and the selected template or reference pattern is identified.

2. **Apply colormap, layout and metrology semantics**
   - Follow `journal-standards.md` §2/§4 for perceptual colormaps, zero-centered or log/symlog norms, discrete readability, SI spacing, uncertainty and publisher font/line floors.
   - **Complete when:** the recipe declares the colormap, scale, discrete levels, units, uncertainty basis and publisher geometry.

3. **Render bare assets and compose the figure**
   - Use `scripts/cff_slice_batch.py` or `scripts/paraview_render.py batch` for 3D assets and watertight slices, then compose with `python -m omp_platform.render.figure_composer`. Follow §8 for Pitot/ultrasonic separation, orientation, headroom and cross-figure consistency.
   - **Complete when:** all required 3D assets and `.npz` slices exist, and the composed figure matches the chosen archetype.

4. **Run 4-Pass, manuscript batch and acceptance checks**
   - Run `python -m omp_platform.render.figure_composer`, `python -m omp_platform.render.journal_figure_audit` and `python -m omp_platform.checks.figure_qc`. Use `--crops-dir` / `--preview-out` for native-DPI crops and accessibility strips, `--graphical-abstract` for GA, and `--batch-dir` for manuscript consistency.
   - Generate the acceptance skeleton with `python -m omp_platform.render.figure_acceptance <run_dir> --write-template`, inspect every panel at 100% against [§9](references/journal-standards.md#9-acceptance-checklist-judgement-recorded-before-submission), fill `qa/acceptance.json`, then rerun without `--write-template`.
   - **Complete when:** all audits are clean, every required acceptance item is recorded, and `python -m omp_platform.render.figure_acceptance <run_dir>` exits 0. Clean script output alone remains `EVIDENCE-COMPLETE`; a named approver is required for `PASS`.

See [tested offline calls](examples/workflow-examples.md) when the client needs concrete request examples.
