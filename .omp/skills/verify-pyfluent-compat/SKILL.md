---
name: verify-pyfluent-compat
description: Verify the real pyfluent-compat stdio MCP server, including its tool surface, read-only session status, compatibility report, and workflow-phase isolation. Use after changes to mcp-compat, omp_platform, MCP configuration, or tool registration.
---

# Verify pyfluent-compat

Primary surface: the `pyfluent-compat` stdio MCP server configured in `.mcp.json`. Secondary surfaces not covered here are the `omp-pyfluent-compat.exe` CLI and the static `web/sim-dashboard/` page.

Every run starts its own server process from `.mcp.json`, performs a real MCP `initialize` / `notifications/initialized` / `tools/list` exchange, optionally calls read-only tools, and stops only the process it started. Do not drive the user's already-running MCP client or call `connect`; these checks never launch Fluent.

## Launch

Run from the repository root:

```powershell
.venv\Scripts\python.exe .claude\skills\verify-pyfluent-compat\scripts\mcp_verify.py --feature doctor
```

The helper reads `.mcp.json`, starts the configured command with its configured environment, and treats the server as ready only after `initialize` returns `serverInfo.name`/`version` and `tools/list` returns the exact unique tool set from `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json`.

There is no database, migration, seed data, or persistent data directory. Readiness is a valid MCP handshake plus the expected tool inventory, not merely a running process. If `.mcp.json` is absent, follow the root README installation steps and create it locally; the helper refuses to guess commands or environment values.

Teardown is automatic: close the server's stdin, wait for exit, then terminate or kill only the owned PID if it does not exit. The result records the PID and cleanup proof.

## Doctor

Run this first whenever the server, tool list, or configuration looks wrong:

```powershell
.venv\Scripts\python.exe .claude\skills\verify-pyfluent-compat\scripts\mcp_verify.py --feature doctor
```

A passing doctor proves:

- the configured command starts from the repository root;
- `initialize` returns a named and versioned server;
- `tools/list` contains no duplicate names;
- the live tool set exactly matches `expected-tools.json`;
- the owned process exits cleanly.

The JSON result is printed and written to the evidence directory named in the command output.

## Drive

Use the feature map in `features/README.md`. Each command drives the real MCP JSON-RPC surface; no test-only endpoint or internal setter is used.

| Feature | Command | Observable proof |
|---|---|---|
| Tool discovery | `... --feature doctor` | exact expected tool inventory, no duplicates |
| Session status | `... --feature session-status` | `session_status` returns `connected: false`, backend identity, endpoint, and capabilities |
| Compatibility report | `... --feature compatibility-report` | `compatibility_report` returns the installed/runtime/profile view without connecting to Fluent |
| Workflow phase | `... --feature workflow-phase` | `audit` hides `apply_cfd_transaction` while retaining `session_status`; `all` restores the mutating tool |

Full invocation pattern:

```powershell
.venv\Scripts\python.exe .claude\skills\verify-pyfluent-compat\scripts\mcp_verify.py --feature <doctor|session-status|compatibility-report|workflow-phase>
```

For a custom proof location, append `--evidence-dir <path>`. Otherwise evidence goes to `runs/_scratch/verify-pyfluent-compat-<UTC-with-microseconds>/`.

## Evidence

Every run retains:

- `transcript.jsonl`: the exact JSON-RPC messages sent and received, including the action and resulting state;
- `result.json`: server identity, tool inventory, tool response or phase proof, owned PID, cleanup result, and bounded stderr tail;
- `stderr.txt`: full stderr for diagnosis.

Proof standards:

- Exercise the real user path: MCP handshake and public tools only.
- Capture both request and response; a final status without the action is incomplete.
- Verify side effects in the response itself: tool inventory changes, connection state, backend identity, and restored phase visibility.
- Do not call `connect`, initialize Fluent, iterate, mutate a case, or write source case/data.
- Do not treat a dry-run label as proof. This helper has no dry-run mode; observe `cleanup.reaped`, `cleanup.returncode`, and the retained transcript.
- Never paste `server-info`, license server values, or environment values into evidence. The helper records configured environment key names only.

## Cleanup

The helper always tears down its owned server in `finally`. Evidence is written after cleanup and is not deleted.

If a run is interrupted before cleanup, read `process_pid` from its `result.json` and stop only that PID. Never kill by process name. Remove scratch state only after archiving the evidence directory.

## Helpers

Executable helper:

```text
.omp/skills/verify-pyfluent-compat/scripts/mcp_verify.py
```

Invocation:

```powershell
.venv\Scripts\python.exe .claude\skills\verify-pyfluent-compat\scripts\mcp_verify.py --feature doctor
```

The helper uses only the Python standard library. It does not import Fluent, PyFluent, NumPy, or the MCP client package.
