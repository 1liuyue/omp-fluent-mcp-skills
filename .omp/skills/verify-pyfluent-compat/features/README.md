# pyfluent-compat verification map

This directory is the maintained source for verifying the user-facing MCP surface of `pyfluent-compat`. Read this index, run the doctor, then use the matching feature file.

## Baseline preconditions

- Repository root is the current directory.
- `.venv/Scripts/python.exe` exists.
- `.mcp.json` contains a local `pyfluent-compat` stdio server configuration.
- `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json` exists.
- No Fluent connection is required or allowed for these journeys.

## Driving conventions

- Start every journey from a fresh helper invocation; the helper owns and stops its server.
- Never attach to the user's existing MCP session.
- Use the public MCP methods and tool names exactly as listed.
- Keep the command, JSON-RPC transcript, response, and cleanup proof together.
- Do not record environment values, `server-info`, or license secrets.

## Proof and skip reporting

- A proof includes the user action and the resulting state, not only the final status.
- `transcript.jsonl` is the action record; `result.json` is the observable end state.
- A mutation journey must also prove restoration. `workflow-phase` restores `all` before cleanup.
- If `.mcp.json` or the expected tool manifest is missing, report the failed precondition; do not substitute a different entry point.
- Evidence survives cleanup under `runs/_scratch/verify-pyfluent-compat-<UTC-with-microseconds>/` unless `--evidence-dir` overrides it.

## Feature entry contract

Each feature file has exactly four H2 sections in this order:

1. `Sub-features`
2. `How to get to it (user POV)`
3. `Driving it with mcp_verify.py`
4. `Gotchas`

## Features

- [Doctor and tool discovery](./doctor.md) covers startup, MCP readiness, exact tool inventory, and clean teardown.
- [Session status](./session-status.md) covers the read-only view of connection state, backend identity, endpoint, and capabilities.
- [Compatibility report](./compatibility-report.md) covers the offline installation/profile report without launching Fluent.
- [Workflow phase isolation](./workflow-phase.md) covers phase-scoped tool visibility and restoration.
