# Domain-only Fluent smoke contract

- Source geometry, mesh, case/data and projects are read-only. Never overwrite the source mesh.
- Use `.omp/skills/fluent-sim-flow/references/steps.md`, `modes.md`, `gates.md`, `execution.md` and `pyfluent-api.md` as the domain contract.
- Create a new run under `projects/sandbox/runs/<case>-<task>-<MMDD-HHmm>/`; keep the Human View at the root and machine evidence under `.evidence/`.
- Record a Permission Grant before any Fluent write. Reading does not authorize initialization or iteration.
- Use 1 core, double precision, headless mode, exactly 5 iterations, then save and reload the case/data pair.
- Preserve finite residuals, source hashes, events, receipts and session cleanup. Mechanical checks never award human `PASS`.
