# Workflow phase isolation

Workflow phase changes the visible MCP tool surface for a single server process. The `audit` phase must hide mutating solver tools while retaining read-only status, and `all` must restore the full surface.

## Sub-features

- `phase-audit` selects the read-only audit phase.
- `phase-audit-hidden` hides `apply_cfd_transaction` from `tools/list`.
- `phase-audit-readonly` retains `session_status`.
- `phase-restore` selects `all` and restores `apply_cfd_transaction`.

## How to get to it (user POV)

- Start an MCP client with the repository's `pyfluent-compat` configuration.
- Call `set_workflow_phase` with `phase="audit"` for read-only auditing.
- Call `set_workflow_phase` with `phase="all"` to restore the full tool surface.

## Driving it with mcp_verify.py

Preconditions:

- `.mcp.json` is configured locally.
- The expected tool manifest exists.
- The journey changes only in-memory MCP tool visibility; it does not connect to Fluent.

- **Enter audit.** Run `.venv/Scripts/python.exe .omp/skills/verify-pyfluent-compat/scripts/mcp_verify.py --feature workflow-phase`. The helper calls `set_workflow_phase` with `{"phase":"audit"}`.
- **Hidden mutation.** Inspect `result.json.phase_proof.audit_hides_apply_cfd_transaction`. It is `true`; the audit `tools/list` omits `apply_cfd_transaction`.
- **Retained read-only path.** `phase_proof.audit_keeps_session_status` is `true`; `session_status` remains visible.
- **Restore full surface.** The helper calls `set_workflow_phase` with `{"phase":"all"}` and proves `apply_cfd_transaction` is visible again through `phase_proof.all_restores_apply_cfd_transaction`.
- **Transcript proof.** Inspect `transcript.jsonl`. It contains both phase changes and both follow-up `tools/list` calls.
- **Cleanup and retention.** Confirm `cleanup.reaped = true` and the evidence files remain after exit.

## Gotchas

- Phase visibility is process-local. A fresh server starts in `all`; never assume the user's existing client changed phase.
- Hiding a tool is not a solver permission boundary; write authorization still requires the normal grant and transaction path.
- Always restore `all` before cleanup so the proof includes recovery.
- Do not call `apply_cfd_transaction` in this journey; its visibility is the observable proof.
