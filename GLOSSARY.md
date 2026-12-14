# AI Fluent Simulation Workflow

The domain language for AI-assisted Fluent simulation, from framing a run through evidence-based delivery and human sign-off.

## Language

**Workflow Step**:
A named stage in the simulation lifecycle with declared inputs, required evidence, gates, recovery route, and approval conditions.
_Avoid_: phase, stage, step (when unqualified)

**Input Contract**:
The declared input roles, provenance, and validity conditions that must be satisfied before a **Workflow Step** may start.
_Avoid_: parameters, arguments

**Evidence Receipt**:
A machine-readable record that a **Workflow Step** produced a result, including its provenance and verdict.
_Avoid_: log, output

**Human Summary**:
A concise human-readable account of a **Workflow Step** result, including verdict, provenance, unverified items, and next action.
_Avoid_: report, narration

**Fail-Closed**:
The policy that missing required input, evidence, or approval blocks progression; `N/A` is allowed only through a declared false premise.
_Avoid_: strict mode, fail-safe

**Fluent Write**:
Any operation that changes solver state, mesh, case/data, or physical setup and therefore requires an approved transaction.
_Avoid_: mutation, update

**Approved Transaction**:
The only authorized path for a **Fluent Write**, combining validation, checkpointing, readback, and rollback on failure.
_Avoid_: write tool, mutation wrapper

**Mechanical Verdict**:
A checker-produced conclusion limited to evidence completeness or failure; it does not assert physical correctness.
_Avoid_: validation result, automated PASS

**Physical PASS**:
A named human approval after non-receipt-only inspection of the evidence for a gate or delivery.
_Avoid_: verified, accepted

**Version-Bound Signoff**:
An approval bound to a contract revision, input digests, and evidence digests; any change invalidates it and requires renewed sign-off.
_Avoid_: approval, acceptance

**Permission Grant**:
A recorded human authorization, captured when a simulation task is first stated, that defines which actions the AI may perform without asking for each step again.
_Avoid_: consent, permission

**Authorization Scope**:
The permission level of a **Permission Grant**: `read-only`, `write-approved`, or `full-delegation`.
_Avoid_: access level, role

**Delegated PASS**:
A `PASS` issued by AI under a `full-delegation` **Permission Grant**, bound to the human grantor and grant record, and distinct from **Physical PASS**.
_Avoid_: auto-PASS, robot approval

**Run Name**:
The user-provided `<case>-<task>` short name combined with creation time, used as the run directory name.
_Avoid_: run ID, task name

**Human View**:
The four user-facing parts of a run: `README.md`, `inputs/`, `case/`, and `results/`.
_Avoid_: output directory, result folder

**Evidence Store**:
The hidden `.evidence/` tree containing machine evidence, historical rounds, logs, receipts, and checkpoints.
_Avoid_: internal directory, metadata folder

**Result Version**:
A numbered post-processing revision within a run, such as `v1` or `v2`, created by re-audit or re-render without changing the run's case/dat.
_Avoid_: round, iteration

**Current Result Version**:
The **Result Version** selected by `current.json` and promoted to the **Human View**.
_Avoid_: latest run, active version

**Artifact Manifest**:
The unique index of artifacts, recording each artifact's step, result version, path, hash, producer, sources, inspection state, and superseded artifact.
_Avoid_: output list, file index

**Run Migration**:
A copy-only transfer of a legacy run into a new current-contract run directory, with inputs re-hashed and all grants, sign-offs, and inspections reset.
_Avoid_: in-place upgrade, run conversion

**Run Index**:
The human-facing `INDEX.md` table that locates direct child runs by folder, case/task name, creation time, mode, status, verdict, and summary.
_Avoid_: run list, output catalog

**Artifact View**:
A manifest-backed operation for listing, previewing, or exporting one run's artifacts without guessing paths or exposing binary content.
_Avoid_: file browser, output viewer
