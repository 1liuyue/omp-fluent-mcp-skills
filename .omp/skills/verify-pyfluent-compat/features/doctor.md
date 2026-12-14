# Doctor and tool discovery

Doctor starts the configured `pyfluent-compat` stdio server, completes the MCP handshake, compares the live tool inventory with the repository's expected manifest, and proves clean teardown.

## Sub-features

- `doctor-start` launches the exact command from `.mcp.json`.
- `doctor-initialize` accepts only a named, versioned MCP server.
- `doctor-tools` requires the exact unique tool set from `expected-tools.json`.
- `doctor-cleanup` proves the owned server process was reaped.

## How to get to it (user POV)

- Configure the MCP client to start `pyfluent-compat` with the repository's `.mcp.json`.
- Run the verification helper from the repository root when checking that the configured server is usable.

## Driving it with mcp_verify.py

Preconditions:

- `.venv/Scripts/python.exe` exists.
- `.mcp.json` contains `mcpServers["pyfluent-compat"]` with a command.
- `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json` exists.

- **Launch and handshake.** Run `.venv/Scripts/python.exe .omp/skills/verify-pyfluent-compat/scripts/mcp_verify.py --feature doctor`. Exit code `0` and `result.json.status = "PASS"` prove the configured server started and returned `serverInfo.name`/`version`.
- **Tool inventory.** Inspect `result.json`. `missing_tools` and `extra_tools` are empty, `duplicate_tools` is empty, and `unique_tool_count` equals `expected_tool_count`.
- **Action record.** Inspect `transcript.jsonl`. It contains `initialize`, `notifications/initialized`, and `tools/list` with the received tool list.
- **Cleanup proof.** Inspect `result.json`. `cleanup.reaped` is `true`; `cleanup.method` is normally `stdin-eof` and `cleanup.returncode` is `0`.
- **Evidence retention.** Confirm `transcript.jsonl`, `result.json`, and `stderr.txt` still exist in the printed evidence directory after the helper exits.

## Gotchas

- A running process is not readiness; the MCP handshake and exact tool inventory must pass.
- `.mcp.json` is local and gitignored. Do not replace it with `.mcp.example.json` placeholders.
- The helper records environment key names only. Never copy environment values or `server-info` into evidence.
- If the helper is interrupted, use the recorded `process_pid`; never kill a process by name.
