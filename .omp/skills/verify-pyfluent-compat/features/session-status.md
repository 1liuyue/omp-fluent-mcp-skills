# Session status

Session status is the read-only MCP view of whether the solve leaf is connected, which backend it would use, and what capabilities it advertises.

## Sub-features

- `session-status-disconnected` proves a fresh server is not connected to Fluent.
- `session-status-backend` reports backend identity and kind.
- `session-status-endpoint` reports `null` when no session exists.
- `session-status-capabilities` returns the advertised capability inventory.

## How to get to it (user POV)

- Start an MCP client with the repository's `pyfluent-compat` configuration.
- Call the `session_status` tool without connecting to Fluent.

## Driving it with mcp_verify.py

Preconditions:

- `.mcp.json` is configured locally.
- The expected tool manifest exists.
- No journey calls `connect`.

- **Run the journey.** Run `.venv/Scripts/python.exe .omp/skills/verify-pyfluent-compat/scripts/mcp_verify.py --feature session-status`. Exit code `0` proves the public tool call completed.
- **Connection state.** Inspect `result.json.tool_call.response`. `connected` is `false` and `endpoint` is `null`.
- **Backend identity.** The same response names the backend and `backend_kind = "pyfluent"`.
- **Capabilities.** The response contains a `capabilities` list; it is not replaced with zero or an empty success stub.
- **Action proof.** Inspect `transcript.jsonl`. It contains a `tools/call` request named `session_status` with empty arguments and the matching response ID.
- **Cleanup and retention.** Confirm `cleanup.reaped = true` and the evidence files remain after exit.

## Gotchas

- `session_status` is safe before `connect`; `connect` is not part of this journey.
- A capability list is advisory inventory, not proof that Fluent is running or licensed.
- Do not infer convergence, conservation, or physical validity from connection state.
- The helper starts a fresh server each time, so the expected state is disconnected.
