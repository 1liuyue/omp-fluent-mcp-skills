# PyFluent MCP compatibility companion

> New to this repository? Start with the root [README.md](../README.md) for prerequisites, environment setup, MCP client configuration, and the reproducible live smoke test.

Project-owned companion for the official `ansys-fluent-mcp`. It does not modify Ansys or `site-packages` source files.

## Supported installation line

- Python 3.12–3.14
- `ansys-fluent-mcp >=0.11,<0.12`
- `ansys-fluent-core >=0.43,<0.46`

`ansys-fluent-mcp 0.11.0` lifted the old `ansys-units==0.15` pin, so `ansys-fluent-core 0.45.0` + `ansys-units 0.16.0` is verified on the local Fluent 2024 R2 SP0 profile (`verify-profile-live`). Note that `core 0.45.0` emits `PyFluentDeprecationWarning` on direct leaf assignments (`#5643`).

Local Fluent 2024 R2 SP0 is below the official PyFluent SP05 support floor. Without a validated local profile, official support is `unsupported`. A matching read-only profile is reported as `degraded` on `current-experimental-profile` with mutations denied. After a discovered, validated, read-back, and restored live mutation passes, the same degraded line reports `verified-mutations` and permits controlled writes; official support remains `unsupported`, and every write still requires live discovery and readback.

## Added behavior

Tool behavior is defined by `src/pyfluent_mcp_compat/_tool_catalog.py`, the handlers, and `tests/`. The non-obvious contracts are listed under **Behavior boundaries** below; `tools/list` remains authoritative.

## Install

See the root [README.md](../README.md) for the single supported installation command and MCP configuration.

## Offline compatibility probe

```powershell
.venv\Scripts\omp-pyfluent-compat.exe `
  --ansys-root "D:\Program Files\ANSYS Inc\v242" `
  --profile-manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json"
```

Exit code `0` means the current line is officially supported. Exit code `2` covers degraded and unsupported verdicts; inspect `reasons` and `runtime_line`. Use `--legacy-verified` only to report an independently verified legacy route; it does not launch or register that endpoint.

Static profile validation:

```powershell
.venv\Scripts\omp-pyfluent-compat.exe verify-profile `
  --manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json" `
  --ansys-root "D:\Program Files\ANSYS Inc\v242" `
  --report "runs\profile-verification.json"
```

Exit code `0` here means the install matches the recorded fingerprint. `EVIDENCE-COMPLETE` is mechanical evidence, not a gate `PASS` or an official-support verdict.

Live compatibility probe (licensed; launches two serial owned sessions that read the source mesh and compare read-only settings/field observations; no Fluent Write, initialization, iteration, or case/data checkpoint is performed):

```powershell
.venv\Scripts\omp-pyfluent-compat.exe verify-profile-live `
  --mesh "<official-small-mesh.msh.h5>" `
  --run-dir "projects/<slug>/runs/profile-live-<UTC>" `
  --iterations 5 `
  --report "projects/<slug>/runs/profile-live-<UTC>/report.json"
```

The same `EVIDENCE-COMPLETE` ceiling applies to live compatibility closure.

## Capability matrix

Branch evidence is derived from a live probe dump, never hand-written:

```powershell
.venv\Scripts\omp-pyfluent-compat.exe capability-matrix `
  --probe "projects/<slug>/runs/sp0-capability-<UTC>/combined-probe.json" `
  --base "projects/<slug>/runs/sp0-capability-<UTC>/capability-matrix.json" `
  --report "projects/<slug>/runs/sp0-capability-<UTC>/capability-matrix.json"
```

A portable branch is `PASS` only when the setting changed on readback and the revert restored the original value. Other statuses:

| Status | Meaning |
|---|---|
| `PASS` | enable + readback + clean recovery, evidenced |
| `PASS-SIDE-EFFECT` | setting toggles as reported, but the revert left other state changed; the evidence names the drift |
| `INTERFACE-VERIFIED` | path and allowed values exist; model not enabled |
| `FAIL` | attempted and rejected, readback unchanged, or recovery failed |
| `UNKNOWN` | not attempted; never a silent pass |

Structured report tools fail closed before touching the solver:

| Error code | Cause |
|---|---|
| `inactive_path` | report command inactive, usually because case data is not loaded |
| `unknown_surface` | surface name proven absent before execution by a complete name discovery |
| `result_incomplete` | the solver report is empty, parses to zero rows, or lacks a parsed row for a requested surface; `requested_surfaces`, `reported_surfaces` and `missing_surfaces` plus the parse `evidence` are returned and `status` is never `ok` — an incomplete parse is never mislabelled `unknown_surface` |
| `path_probe_failed` | command/active-status discovery failed or returned no state; solver execution is skipped |
| `validation_failed` / `validation_unavailable` | the generated call failed the backend `validate_code` seam, or the backend has no such seam; `run_code` is never called |
| `domain_required` / `unknown_domain` | `domain` was omitted when `domain` is active and discovery does not show exactly one domain, or the explicit domain is absent from a complete list. `mixture` is not assumed (when `domain` is inactive on single-phase cases, `domain` may be omitted) |
| `invalid_arguments` | unsupported operation or empty surface or zone list |
| `invalid_denominator` | flux-balance denominator unknown, `reference` without a positive finite `reference_value`, or `reference_value` with another denominator |
| `invalid_flux_value` | a supplied boundary flux is not a finite number |

## Behavior boundaries

**Conservation denominator contract.** `compute_flux_balance` never invents a normalisation denominator. Without an explicit `denominator` it returns only the signed `net` (plus `reported_net`, `reported_net_delta`, `units`) and reports `denominator=null`, `relative_imbalance=null`, `relative_imbalance_status=suppressed-denominator-not-declared`. Declared denominators are `total-inflow`, `total-outflow`, `gross-flow`, `smallest-boundary` and `reference` (`reference` requires a positive finite `reference_value`). A single-sided balance (`single_sided=true`: no inflow, no outflow, or only zero fluxes) never produces a relative imbalance even with a declared denominator (`suppressed-single-sided`), because such a ratio cannot serve as a conservation criterion. Every response carries `sign_convention`, `denominator_mode`, `denominator_terms` and an auditable `denominator_definition`, so the口径 used for a percentage is always restated next to the number.

**Surface discovery and result completeness.** Upstream `get_command_arguments` slices `allowed_values` to 25 entries, so that list is only trusted as complete when it is shorter than the cap (or when the untruncated `get_allowed_values` seam answers). Names missing from a possibly truncated list are never rejected up-front. After execution, every requested surface must have a parsed result row regardless of discovery status; empty, zero-row or missing-row stdout returns `result_incomplete`, never `ok` or a fabricated `unknown_surface`. Surface names containing brackets remain valid data rows; only true header, separator-rule and unit lines are excluded from parsing.

**Installation root contract.** `compatibility_report` resolves exactly one install root, in this order: an explicit `ansys_root` argument (highest priority, but when a profile is configured it must resolve the same as the manifest's `source.ansys_root` — the comparison folds Windows case and separators — otherwise the tool fails closed with `ansys-root-profile-mismatch`); the configured profile manifest's `source.ansys_root` when no explicit root is passed (a missing, unreadable, or root-less manifest is a structured `profile_configuration_error` carrying a `reason` of `manifest-missing` / `manifest-unreadable` / `manifest-missing-ansys-root`); otherwise a single valid `AWP_ROOT*` environment variable. Several `AWP_ROOT*` variables without a profile fail closed with `ambiguous-ansys-root` listing the candidates — the lexicographically largest is never picked. The compatibility report and the profile gate therefore describe the same install, and error payloads carry only root paths and `AWP_ROOT*` candidates, never other environment values.

**Compare lifecycle.** `compare_files` launches two owned Fluent sessions and returns one `sessions[]` record per file: `launched`, `read_ok`, `snapshot_summary` and a `cleanup` proof (`status` = `confirmed` / `timeout` / `error` / `still-connected` / `unverified` / `not-started`, plus `verified_by`). `status="ok"` is impossible unless both cleanups are proven; otherwise the tool returns `compare-cleanup-unconfirmed` (or `compare-launch-failed` / `compare-read-failed` / `compare-snapshot-failed`) and keeps the completed snapshot summaries plus `partial_result` so nothing already computed is lost. If the first session fails, the second is not started and its record says `not-started`.

**Tool annotations.** Behavior hints for the companion tools come from the public `tool_annotations_for` extension point (`pyfluent_mcp_compat.annotations`), never from the installed package map: `compatibility_report`, `compute_flux_balance`, `audit_mesh_h5`, `convert_operating_point`, `physics_oracle_check`, `query_pitfalls`, `preflight_resources`, `autopilot_evaluate`, `audit_monitor_out`, `audit_yplus_distribution`, `compute_gci_sensitivity`, and `audit_figure_vision` are read-only and idempotent (`READ_ONLY`); `compare_files`, `compute_surface_integral`, and `compute_boundary_flux` are not read-only and not idempotent (`SESSION_OR_PROCESS`: they launch sessions or drive the solver); `dpf_probe_results`, `workbench_status`, `render_xy_plot`, `render_case_figure`, `audit_step_geometry`, and `validate_vs_field` are not read-only, destructive, and not idempotent (`WRITES_OUTPUT`: they create/overwrite output files and/or spawn child processes). Session-launching and output-writing tools are `idempotentHint=False` because repeating them allocates new sessions, license slots, and output files — blind retry is not safe. Each tool description states its side effects. Treat a missing or read-only annotation as a claim to verify, not as proof. Companion error payloads include `error_class` (`configuration`, `precondition`, `probe`, `output`, `integrity`, `unavailable`).

**Schema service pack provenance.** `compatibility_report` reports `schema_service_pack_source` (`generated-tree` or `unavailable`) and `schema_service_pack_evidence`. `schema_service_pack` is non-null only when the generated tree's own `fluent_version.py` carries it. A profile manifest's installation service pack is never copied onto the schema; the installation pack remains `fluent_service_pack`. A missing schema service pack stays `null` and is never guessed from a directory name.

The peripheral tools (`dpf_probe_results`, `workbench_status`, `render_xy_plot`, `render_case_figure`) run bounded standalone scripts as subprocesses of their own dedicated interpreters — never cross-environment imports. Interpreters are configured via `OMP_PYFLUENT_DPF_PYTHON`, `OMP_PYFLUENT_WORKBENCH_PYTHON`, `OMP_PYFLUENT_PLOT_PYTHON` and `OMP_PYFLUENT_VIZ_PYTHON` (defaults to the server's own interpreter); a missing interpreter fails closed with `environment_not_configured` / `interpreter_missing`. DPF and Workbench child payloads must report `cleanup.ok`; DPF additionally requires `inputs_unchanged=true`. Figure and XY tools verify their output files and non-blank rendering receipts instead.

**XY plot contract.** The `render_xy_plot` handler signature is the public MCP schema: legacy `x`/`y`/`out_png` remain, and `series`, `x_units`, `y_units`, `x_definition`, `y_definition`, `invert_y`, `formats` and `source_run_dir` are optional. `series` is mutually exclusive with top-level `x`/`y`; both together return `invalid_arguments`. Each series declares `source` (provenance text or a run-relative `.csv`/`.json` data file resolved against `source_run_dir`), `label` (legend) and `kind` (`line` connects points only when the caller asserts a known contour order; `scatter` is the default for multi-valued geometry). Overlaid series require explicit axis `x_units`/`y_units` and every series unit must be compatible with its axis, otherwise `incompatible_units`; a repeated-x line records a `line_series_repeated_x` warning. `formats` accepts `png`, `pdf` and `svg` and `invert_y` renders a descending Y limit pair. The receipt keeps every legacy metric and adds `mode` (`legacy`/`series`), `axes` (`label`/`units`/`definition`/`inverted` per axis), `series` (`source`/`label`/`kind`/`point_count`/units/data limits — never the raw arrays) and `files` (absolute path and bytes per format). `out_png` is the PNG path in legacy mode and the output base path in series mode. Geometry source paths stay run-relative in the receipt; a receipt proves the export, not the meaning of the data, so the figure still needs `inspected: true` semantic review.

`compatibility_report` treats configured `PYFLUENT_CODEGEN_OUTDIR` as authoritative. A missing configured tree returns `generated-root-not-found`; it is never silently replaced by the installed package schema. When the tree carries no `fluent_version.py`, the report gives the directory version and leaves the schema service pack unknown even if a verified profile records an installation service pack.

The executable profile is enforced, not just reported. `connect` returns `profile_missing`, `profile_unreadable`, `profile_configuration_error`, or `profile_stale` for missing, malformed, incomplete, unsigned, tampered, or runtime-mismatched configured profiles. Compatibility discovery rechecks the same recorded hashes before allowing mutations. `OMP_PYFLUENT_ALLOW_STALE_PROFILE=1` is the explicit reviewed override.

**Installation identity.** An explicit `ansys_root` is accepted only when it matches the configured profile manifest's `source.ansys_root`. With a profile and no explicit root, that manifest root is authoritative. Without a profile, exactly one `AWP_ROOTnnn` may supply the default; multiple configured installations return `ambiguous-ansys-root` instead of selecting the lexicographically newest one.

Species and multiphase are not reversible by toggling in v242 SP0: enabling species moves the fluid-zone material to `mixture-template` and reverting reassigns `air`; enabling VOF also rewrites discretization. Recovery is a case reload, which the matrix records as `PASS` with `"recovery": "case reload"`.

## Catalog policy

The official merged `api_objects.json` has no reliable Fluent-version label, so `find_api` is disabled by default. A generated external catalog is enabled when `FLUIDS_MCP_API_OBJECTS_PATH` exists and `OMP_PYFLUENT_CATALOG_VERSION` matches the live Fluent version; every result still requires a live probe before mutation. Set `OMP_PYFLUENT_ENABLE_MERGED_CATALOG=1` only to allow advisory search over an unlabeled or mismatched catalog.

For an SP0 profile, set `PYFLUENT_USE_RUNTIME_PYTHON_CLASSES=1`, point `PYFLUENT_CODEGEN_OUTDIR` at a stable external generated tree, and set `OMP_PYFLUENT_PROFILE_MANIFEST` to its validated manifest. Do not point persistent MCP configuration at an expendable `runs/` directory. The project configs provide these values for `pyfluent-compat`.

Every mutation still follows:

```text
find candidate → probe live path → check active/writable/allowed values → validate → execute → read back
```

## Tests

```powershell
$env:PYTHONPATH = "src"
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Tests cover profile verification/fingerprints, compatibility verdicts and service-pack provenance, catalog routing, structured reports, the explicit flux-balance denominator contract (undeclared, single-sided and every declared denominator), the `validate_code` seam before solver execution, truncated surface discovery versus truly unknown names, sequential session residency, compare cleanup proof and cleanup failure, server tool registration, and companion tool annotations. The live verifier separately launches Fluent and requires a license.
