# License recovery subflow

Use when a planned live Fluent operation cannot check out a license, the license manager/vendor daemon is unavailable, or a recovered service has not yet been proven by Fluent. This is an Environment-gate recovery branch, not a simulation mode.

## Composition choice

Keep license recovery as a separate skill. It has an independent trigger, privileged operating-system actions, security/compliance constraints and a completion criterion that is useful outside a simulation run. Merging it into this skill would force every Fluent task to load platform-specific FlexNet procedures.

Preferred adapter: load and follow the sibling skill `ansys-license-recovery` only when it exists **and** capability discovery confirms Windows, a local Ansys FlexNet manager, executable `lmutil`, a locally administered endpoint and sufficient read/operation permissions. Remote servers, Linux/container deployments or vendor-managed licensing use the site's authorized license-operations procedure. No compatible adapter leaves Environment BLOCKED.

## Handoff contract

Pass only:

- target Ansys/Fluent product version and executable discovered during Preflight;
- sanitized checkout error and transcript/log paths;
- license endpoint/service identity without passwords or license keys;
- parent simulation run id and a dedicated recovery output directory;
- authorization boundary for reread, service start/restart, configuration changes and elevation.

Do not copy license-file feature lines, keys, server-info passwords or credentials into the simulation evidence.

Expected return follows `references/license-recovery-contract.json`:

```json
{
  "status": "PROBE_PASS|BLOCKED|UNKNOWN",
  "functional_recovery": null,
  "integrity_compliance": "PASS|RISK|UNKNOWN",
  "branch": "ONLINE|DAEMON_EXITED|SERVICE_DOWN|HOSTID_MISMATCH|UNKNOWN",
  "diagnosis": "ONLINE|STARTUP_HOSTID_ENUMERATION_GAP|HOSTID_TYPE_UNSUPPORTED|ENDPOINT_CONFIG_MISMATCH|...",
  "endpoint_valid": true,
  "license_ambiguous": false,
  "root_ambiguous": false,
  "service_ambiguous": false,
  "root_cause_eliminated": false,
  "log_parse_status": "OK|LOG_MISSING|LOG_READ_FAILED",
  "integrity_findings": [
    {"path": "<path>", "signature_status": "Valid|HashMismatch|...", "sha256": "..."}
  ],
  "inventory_summary": {
    "root_selection": "...",
    "service": "...",
    "port": "1055@localhost",
    "vendor": "ansyslmd"
  },
  "evidence_directory": "<path>",
  "probe": {
    "product_version": "...",
    "precision": "double",
    "processes": 1,
    "loaded_case": false,
    "initialized": false,
    "iterated": false,
    "exit_code": 0,
    "checkout_and_return_observed": true
  }
}
```

`PROBE_PASS → true`, `BLOCKED → false`, `UNKNOWN → null`. Functional recovery and license integrity/compliance are separate conclusions; an integrity risk may remain after a successful checkout. `branch` stays within the five-value enum; diagnostic fields such as `diagnosis`, `endpoint_valid`, `license_ambiguous`, `root_ambiguous`, `service_ambiguous`, `root_cause_eliminated`, `log_parse_status`, `integrity_findings` and `inventory_summary` are reported independently and do not change branch semantics. When `integrity_compliance=RISK`, keep the evidence and do not authorize simulation or modify license artifacts on the strength of a functional `PROBE_PASS`.

## Closed loop

1. **Detect:** preserve the original Fluent checkout error. Confirm it is licensing, not version incompatibility, memory pressure, bad arguments or a crashed solver.
2. **Protect:** if a live solver still responds, save a new checkpoint before license operations. Record session ownership; do not terminate unrelated processes.
3. **Delegate:** invoke `ansys-license-recovery`. Its recovery output is a child evidence run linked from the simulation `events.jsonl`.
4. **Accept return only on probe:** service `Running`, vendor daemon `UP`, `lmstat`, MCP handshake or screenshot alone do not pass. Require a no-case, no-initialization, no-iteration Fluent launch that checks out and returns the target license and exits cleanly.
5. **Re-enter Preflight:** rediscover active product/version, recheck license endpoint and run one controlled Fluent connection/health check. The recovery probe authorizes no simulation work by itself.
6. **Resume:**
   - original solver alive → reconnect and prove loaded case/data plus iteration/time state;
   - original solver died → launch one compatible session and load the latest verified checkpoint pair;
   - no checkpoint → return to the mode's normal fresh/resume decision; never invent state.
7. **Re-verify:** Environment, Resource capacity and every gate invalidated by process death, rollback or restart. Continue only inside the original resource/stopping authorization.
8. **Block:** on host-id mismatch, unavailable entitlement, untrusted/tampered license artifacts, unresolved UNKNOWN, or failed probe. Report the legal/administrative action required; never patch binaries or forge/modify license content.

## Recurrence

A successful reread/restart may be functional recovery without root-cause removal. Link recurrence evidence and state whether prevention needs service configuration or infrastructure support. Repeated blind rereads/restarts are not a recovery loop.