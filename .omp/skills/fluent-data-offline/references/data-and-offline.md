# PyFluent Data, Offline Readers & Transfer Reference

## 1. Zero-License Offline Readers (`ansys.fluent.core.offline`)

| Reader | Strengths | Limitations |
| --- | --- | --- |
| `CaseFile` | Reads `.cas`/`.cas.h5`/`.cas.gz`/`.flprj` in milliseconds; exposes `precision()`, `num_dimensions()`, `input_parameters()`, `output_parameters()`, `rp_vars()`, `config_vars()`, and `get_mesh()` (`get_surface_ids/names/locs/connectivity/vertices`). | Metadata + mesh only (pair with `DataFile` for solution fields). |
| `DataFile` | Paired with `CaseFile`; exposes `variables()` (`flow-time`, `solvertime`, `time-step`), `get_phases()`, `get_face_variables(phase)`, `get_cell_variables(phase)`, `get_face_scalar_field_data()`, `get_face_vector_field_data()`. | Read-only; cannot create new interior planes or run solver flux reports. |
| `ExpressionBuilder` | Constructs type-safe Fluent expression strings offline with `VariableCatalog` (e.g. `builder.reductions.area_ave(...)`) prior to assigning `named_expressions`. | Evaluated only when pushed to a live solver. |
| `FileSession` | Mimics live session `fields.field_data` facade (supports `new_batch()` and `phase-N:SV_*`). | Higher overhead than `CaseFile`/`DataFile`; lacks `rp_vars` and `scheme`. |

## 2. Live FieldData vs SolutionVariableData (SVAR)

- **`FieldData`** (surface-centered, read-only):
  - Requests: `SurfaceFieldDataRequest` (`Vertices`, `FacesNormal`, `FacesCentroid`, `FacesConnectivity`, `flatten_connectivity=True`), `ScalarFieldDataRequest`, `VectorFieldDataRequest`, `PathlinesFieldDataRequest`.
  - Always batch via `new_batch().add_requests(...).get_response()` to minimize gRPC round-trips.
- **`SolutionVariableData`** (zone-centered, read/write):
  - Inspect metadata via `solution_variable_info.get_zones_info()` and `get_variables_info(zone_names, domain_name)`.
  - Read/write via `get_data()`, `create_empty_array()`, `set_data()` (NumPy `float64`). Requires explicit write authorization, pre-write checkpoint, and readback verification.

## 3. Functional & Object-Oriented Reductions

- `from ansys.fluent.core.fields.reduction import functional as reduction` supports cross-session aggregation across multiple solver instances.
- Boundary/face-zone-only operators: `volume`, `mass_flow_average`, `mass_flow_average_absolute`, `mass_flow_integral`, `mass_average`, `mass_integral` (not valid on user-defined surfaces).

## 4. Multi-Session Transfer & Context Isolation

- `CaseSnapshot.from_session(base).apply_to(*workers, include_mesh=False)`: transfers full settings + Scheme `rp-vars` across refined grids while keeping each worker's mesh (strict zone-name check).
- `PureMeshing.transfer_mesh_to_solvers(solvers=[s1, s2])`: zero-disk mesh fan-out.
- `with using(session)`: `contextvars`-based session isolation for concurrent or async Python workflows.

## 5. Read-only live inspection

- Prefer `PrePost.from_install()` or `PrePost.from_connection()` for live inspection and post-processing; this route physically blocks iteration and solver setup mutation.
- Record session ownership and verify `session_status` before reading. `PrePost` is a live read-only route, not a zero-license offline reader, and it does not authorize case replacement or initialization.

## 6. Unit-safe values

- Resolve field and reduction names through `VariableCatalog`; record the descriptor with every extracted value.
- Use `state_with_units()`, `as_quantity()` and `ansys.units.Quantity` (or `(value, unit)` pairs) for unit-safe reads and writes.
- Settings default to SI while TUI/Scheme evaluate in current Fluent units; convert explicitly before comparing and retain the conversion in the evidence.

## 7. Direct HDF5 Species Extraction & Meshed-Area Conservation

- **VTK `SV_Y` 2D-array bug**: `vtkFLUENTCFFReader` scrambles 2D `(N, n_species)` `SV_Y` cell arrays in Fluent `.dat.h5` files (producing corrupted ~0.5 column means). Never read multi-species `SV_Y` through VTK; use `omp_platform.species_and_offline.read_h5_species_mass_fraction(dat_path, species_index=0)` (`h5py` direct read of `results/1/phase-1/cells/SV_Y/1[:, idx]`) and attach the 1D array to the mesh.
- **Meshed boundary area for small nozzles**: For dilution / injection conservation (`V_T1 = v_tracer * A_nozzle`), always use the actual discretized mesh face area from `mesh_result.json` / Fluent flux reports rather than the analytic circle area (`pi * r^2`), which can differ by ~2% on millimeter-scale polygonized nozzles and introduce systematic bias in downstream concentration error.
- **Verify mixture species order before indexing `SV_Y`**: Never hard-code `species_index=0` for external `.cas.h5`/`.dat.h5` pairs. Always inspect `settings/Rampant Variables` (`mixture-template` → `(species (names (...)))`) first: if an external case ordered `(smoke sf6)`, the trace species is column `1` rather than `0`.
- **HDF5 face-to-cell `c1` offset**: In Fluent CFF HDF5 (`meshes/1/faces/`), `c0/1` spans all faces (`1..N_faces`) while `c1/1` spans interior faces only (starting at its `minId` attribute). Always slice face arrays by `c1.attrs['minId'] - 1` when pairing `c1` with face centroids or `SV_FLUX`.
