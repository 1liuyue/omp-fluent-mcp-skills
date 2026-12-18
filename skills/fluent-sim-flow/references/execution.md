# Execution Protocol (Ansys Fluent 2024 R2 / v242)

## 1. Preflight & Connect
- Verify environment with `omp-fluent doctor` (or `session_status` / `compatibility_report`).
- Confirm absolute input/output paths; pair `.cas.h5` and `.dat.h5` by metadata and zone names, not timestamps alone.
- Run zero-license checks first: `audit_step_geometry` (CAD non-ASCII/watertight), `audit_mesh_h5` (garbled zone names, recursive `ctype`), `inspect_saved_case` (fields, ranges, metadata), and `cfd_preflight` (operating point, physics oracle, host RAM/commit/disk).
- Launch headless with minimum cores needed for inspection; treat any client timeout (> 30 s) as unknown state and poll `session_status` (`operation=` / `state=`) until `state=finished`.
- Always clean up owned sessions via `disconnect`; never terminate an attached user-owned session without explicit permission.

## 2. Discover Before Mutating
For every setting or workflow change:
1. Locate path with `search_api`, `settings_outline`, or `describe_path`.
2. Check activity and allowed values (`get_state`, `is_active()`, `allowed_values()`).
3. Validate syntax with `validate_code` if needed.
4. Execute through `apply_cfd_transaction` (which arms a checkpoint, applies the patch, reads back `expected_readback` or `verification_probe`, and rolls back automatically on failure).

## 3. Meshing Workflow Protocol
- Copy source CAD to `<run_dir>/geometry/`; if STEP contains non-ASCII labels (`freeparts-____`), generate an ASCII-cleaned copy via `audit_step_geometry` (`clean_output_path=<new run-owned STEP path>`) and verify `topology_match=true`.
- Open a meshing workflow factory (`watertight`, `fault_tolerant`, etc.) once per session; switching factories requires a new session.
- Read/write task arguments on live `task._task.Arguments` (public `arguments()` cache is not live readback); probe `.is_active()` on conditional controls (e.g., `BufferLayers` is active only when `UseSizeField == "no"`).
- **Multi-wall merge**: if > 1 boundary zone is neither inlet nor outlet, ask the user whether to merge before meshing/solving. Keep CAD faces separate through volume mesh and merge post-volume (`merge_face_zones`), verifying relative area diff `< 1e-3`.
- **Volumetric BOIs**: insert via `create_local_refinement_regions` under `Add Local Sizing` (`CreationMethod="Box"`, `SizeRelativeLength="Directly specify coordinates"`, `AddChildAndUpdate()`), aligning `Surface MinSize * 2^k` octree tiers.
- After `switch_to_solver()`, the meshing handle is dead; verify `session_status` `connected: true` and audit the written `.msh.h5` with `audit_mesh_h5` + `mesh_quality`.

## 4. Six-Step Numerical Readiness (Before Iterating)
1. **Formulation**: steady vs transient, compressibility, gravity, energy/species, conserved fluxes.
2. **Turbulence & near-wall**: match turbulence model to first-layer height and target `y+`.
3. **Topology & BCs**: read back every zone name, role, interface, and BC value live.
4. **Properties & inlet turbulence**: compute Re, hydraulic diameter `D_h`, and inlet `k`/`epsilon`/`omega` deterministically (`cfd_preflight`).
5. **Discretization**: record P-V coupling, gradients, momentum/turbulence schemes, URF or pseudo-time scale.
6. **Monitors & limits**: define report definitions/monitors, stopping criteria, max iterations, and checkpoint cadence before iterating.

## 5. Solve, Extract & Close
- Fresh solves: start with bounded first-order segment → checkpoint → switch to second-order → bounded verification segment. Resumed solves: never re-initialize.
- While a solve runs, `get_monitors` and `interrupt_solver` are live-safe; other solver tools return `operation_in_progress`.
- Deduplicate streamed monitor rows by iteration; compute `min`/`max`/`mean`/`last` from the complete history (with iteration index), never an eyeballed tail line.
- Close conservation with `compute_flux_balance` / `compute_boundary_flux` (recording signed fluxes, denominator, and sign convention separately).
- Save final `.cas.h5`/`.dat.h5` pair inside the run directory, verify reloadability, and call `disconnect`.
