# Version-bound Workflow Contract and Delegated Authority

AI-assisted Fluent simulation will use one versioned workflow contract, parsed by `gate_table.Contract` from `references/steps.md` and frozen into each run, with the five-phase lifecycle as the canonical axis and tool phases / evidence levels as projections. Gate sign-off is bound to the contract revision, input digests, and evidence digests; a human may grant scoped authority at task start, and `full-delegation` permits AI to continue through a `Delegated PASS` without impersonating a human `Physical PASS`.

## Consequences

- Missing required inputs, evidence, approvals, or grants fail closed before a Fluent write.
- Historical runs remain read-only compatible; migration creates a new run and requires renewed sign-off.
- Full delegation never authorizes source overwrite, license/resource bypass, or external publication.
