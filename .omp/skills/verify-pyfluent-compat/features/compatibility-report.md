# Compatibility report

Compatibility report is the offline MCP view of the installed Fluent/PyFluent line, schema provenance, and configured profile without launching a solver session.

## Sub-features

- `compatibility-identity` reports the resolved installation and package line.
- `compatibility-schema` reports schema source and service-pack provenance.
- `compatibility-profile` reports the configured profile state and limitations.
- `compatibility-offline` completes without calling `connect` or starting Fluent.

## How to get to it (user POV)

- Start an MCP client with the repository's `pyfluent-compat` configuration.
- Call `compatibility_report` with no arguments to inspect the current installation/profile line.

## Driving it with mcp_verify.py

Preconditions:

- `.mcp.json` is configured locally.
- The expected tool manifest exists.
- The journey does not call `connect`, `run_code`, or any solver mutation.

- **Run the journey.** Run `.venv/Scripts/python.exe .omp/skills/verify-pyfluent-compat/scripts/mcp_verify.py --feature compatibility-report`. Exit code `0` proves the public tool call completed.
- **Report body.** Inspect `result.json.tool_call.response`. It contains the compatibility report fields returned by the server, including runtime/schema/profile information.
- **Offline proof.** Inspect `transcript.jsonl`. The only tool call is `compatibility_report`; there is no `connect`, `run_code`, or iteration request.
- **Process proof.** Inspect `result.json.cleanup`. The owned MCP server is reaped after the report returns.
- **Evidence retention.** Confirm `transcript.jsonl`, `result.json`, and `stderr.txt` remain in the printed evidence directory.

## Gotchas

- `EVIDENCE-COMPLETE` from a profile check is mechanical evidence, not official Ansys support or a gate `PASS`.
- v242 SP0 is below the official SP05 support floor; report the limitation instead of upgrading the claim.
- A missing configured generated tree must fail closed; never silently substitute the installed package schema.
- Do not paste `server-info`, license values, or environment values into evidence.
