# PyFluent Data, Offline Readers & HDF5 Reference

## 1. Zero-License Offline Readers (`ansys.fluent.core.offline`)

| Reader / Tool | Strengths | Limitations |
| --- | --- | --- |
| `CaseFile` | Reads `.cas`/`.cas.h5`/`.flprj` in milliseconds: `precision()`, `num_dimensions()`, `input_parameters()`, `output_parameters()`, `rp_vars()`, `config_vars()`, `get_mesh()`. | Metadata + mesh only (pair with `DataFile` for fields). |
| `DataFile` | Paired with `CaseFile`: `variables()`, `get_phases()`, `get_face_variables(phase)`, `get_cell_variables(phase)`, `get_face_scalar_field_data()`, `get_face_vector_field_data()`. | Read-only; cannot create new interior planes or run solver flux reports. |
| `ExpressionBuilder` | Builds type-safe Fluent expressions offline with `VariableCatalog` (`builder.reductions.area_ave(...)`). | Evaluated only when pushed to a live solver. |
| `FileSession` / MCP `inspect_saved_case` | Mimics `fields.field_data` facade (`new_batch()`, `phase-N:SV_*`). | Lacks `rp_vars`, `scheme`, and solver settings tree. |

## 2. Live FieldData vs SolutionVariableData (SVAR)
- **`FieldData`** (surface-centered, read-only): `SurfaceFieldDataRequest` (`Vertices`, `FacesNormal`, `FacesCentroid`, `FacesConnectivity`, `flatten_connectivity=True`), `ScalarFieldDataRequest`, `VectorFieldDataRequest`. Always batch via `new_batch()`. On v242, accepts face/surface zones only.
- **`SolutionVariableData`** (zone-centered, read/write): inspect metadata via `solution_variable_info.get_zones_info()` / `get_variables_info()`; read/write volumetric arrays via `get_data()` / `set_data()` (`float64`) with pre-write checkpoint and readback.

## 3. Reductions, Transfer & Units
- Boundary/face-zone-only reductions: `volume`, `mass_flow_average`, `mass_flow_average_absolute`, `mass_flow_integral`, `mass_average`, `mass_integral` (not valid on arbitrary user surfaces).
- `CaseSnapshot.from_session(base).apply_to(*workers, include_mesh=False)` transfers settings and `rp-vars` across refined grids with strict zone checking.
- `PureMeshing.transfer_mesh_to_solvers(solvers=[...])` performs zero-disk mesh fan-out; `with using(session)` isolates concurrent contexts.
- Settings API uses SI; TUI/Scheme uses current Fluent display units. Convert explicitly before comparing.

## 4. Direct HDF5 Species Extraction & CFF Indexing
- **VTK `SV_Y` 2D-array bug**: `vtkFLUENTCFFReader` scrambles 2D `(N, n_species)` `SV_Y` cell arrays in Fluent `.dat.h5` files. Read `results/1/phase-1/cells/SV_Y/1[:, idx]` directly via `h5py` (or `omp_platform.species_and_offline.read_h5_species_mass_fraction` from the installed `omp-fluent-mcp` package).
- **Verify species order first**: inspect `settings/Rampant Variables` (`mixture-template` → `(species (names (...)))`) before choosing `species_index`.
- **Meshed nozzle area**: for millimeter-scale injection/dilution conservation, use the discretized mesh face area from flux/mesh reports rather than analytic `πr²` (polygonization can shift area by ~2%).
- **HDF5 `c1` offset**: in Fluent CFF HDF5 (`meshes/1/faces/`), `c0/1` spans all faces while `c1/1` spans interior faces starting at `c1.attrs['minId']`. Slice by `minId - 1` when pairing `c1` with face centroids or `SV_FLUX`.
