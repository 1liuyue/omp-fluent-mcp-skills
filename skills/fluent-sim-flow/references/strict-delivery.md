# Strict Delivery Track (`policy="strict"`)

Use this track for formal engineering deliveries, thesis chapters, or audited handovers where every gate, authorization grant, and human sign-off must be version-bound.

## 1. Enable Strict Mode
Configure the machine or project with `policy = "strict"` (and optionally `tool_profile = "full"` to expose administrative MCP tools):
```bash
omp-fluent mcp-config --client antigravity --policy strict --tool-profile full
```
Inspect the canonical contract documents directly from the MCP server resources (always in sync with the installed validator):
- `omp://docs/gates` — gate IDs, premises, pass criteria, verdict state machine, and dependency order
- `omp://docs/modes` — task modes (`audit`, `post-only`, `setup`, `mesh`, `resume`, `fresh-solve`, `study`), preconditions, and decision policy
- `omp://docs/steps` — frozen workflow step IDs and completion predicates
- `omp://docs/templates` — `run.json`, `gates.json`, `events.jsonl`, and `outputs.json` schemas
- `omp://docs/validator-map` — rule-to-checker mapping

## 2. Lifecycle Closure Checklist
1. **Create & freeze run**: call `create_run` (or `omp-fluent init-run ...`) to freeze inputs (SHA-256), `premises`, `metrics`, `criteria`, `limits`, and `steps_sha256`.
2. **Record authorization**: call `request_permission_grant` (`read-only`, `write-approved`, or `full-delegation`) and record the human grantor's reply before any Fluent write.
3. **Execute & persist evidence**: apply all solver writes through `apply_cfd_transaction` so checkpoints, readbacks, and receipts commit atomically to `.evidence/`.
4. **Run mechanical validation**:
   ```bash
   omp-fluent validate-run <run_dir> --check-inputs
   ```
   Exit code `0` is mandatory before claiming `EVIDENCE-COMPLETE`.
5. **Optional multi-agent review trail**: if your workspace enables multi-model review roles (`cfd-pre-checker` / `cfd-runner` / `cfd-final-reviewer`), archive the decision trail to `.evidence/reviews/decision_audit_trail.md` before final sign-off.
6. **Human sign-off & promotion**: mechanical validation caps at `EVIDENCE-COMPLETE`. Record named human `Physical PASS` (or `FAIL-ACCEPTED`) via `approve_gate` after non-`receipt-only` inspection, then promote the active result version with `promote_round`.
