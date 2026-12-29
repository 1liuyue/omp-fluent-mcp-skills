"""Lazy-loaded, session-isolated live PyFluent backend for Ansys Fluent 24.2 SP0."""
from __future__ import annotations

import contextlib
import copy
import json
import importlib.util
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, NoReturn

from omp_platform.post.cff_pair import validate_pair
from omp_platform.tx.case_spec_ir import CompiledTransactionPlan, is_finite_number, scan_non_finite
from omp_platform.tx.execution import SolveControl, confirmed_rollback
from omp_platform.utils import sha256_file as _sha256_file
from .shared_boundaries import choice_node
from .steady import (
    apply_restart_transitions,
    apply_stage,
    configure_flow,
    inlet_mode,
    numerics,
    run_stage,
    surface_fluxes,
    verify_settings,
)
from .monitored import monitored_stage
from .lifecycle import SessionLifetime
from .transient_runner import transient_io

_LAUNCH_CWD_LOCK = threading.Lock()
_RELAXATION_KEYS = {'urf_pressure': 'pressure', 'urf_momentum': 'mom'}
_BOUNDARY_GROUPS = {'set_velocity_inlet': 'velocity_inlet', 'set_mass_flow_inlet': 'mass_flow_inlet',
                    'set_wall_heat_flux': 'wall'}


def _boundary_node(session, kind, name):
    """Resolve the native selector for both edits and readback, never a cached target."""
    group = getattr(session.settings.setup.boundary_conditions, kind)
    names = group.get_object_names()
    if not isinstance(names, (list, tuple)) or names.count(name) != 1:
        raise ValueError(f'Missing or ambiguous {kind} boundary: {name}')
    observed = names[names.index(name)]
    bc = group[observed]
    if kind == 'wall':
        choice_node(bc.thermal.thermal_condition, 'heat flux', None, name)
        return observed, bc.thermal.heat_flux.value
    inlet_mode(bc.momentum, kind.replace('_', '-'), observed, write=False)
    field = bc.momentum.velocity if kind == 'velocity_inlet' else bc.momentum.mass_flow_rate
    return observed, field.value


def _relaxation(state, key):
    value = state.get(key) if isinstance(state, dict) else None
    return value if is_finite_number(value) and 0 < value <= 1 else None


class BackendUnavailableError(RuntimeError):
    """Raised when live PyFluent backend is requested without ansys-fluent-core installed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _has_pyfluent() -> bool:
    try:
        return importlib.util.find_spec("ansys.fluent.core") is not None
    except (ModuleNotFoundError, ValueError):
        return False


def _sanitize_server_info(payload: dict[str, Any]) -> dict[str, Any]:
    """Strip any credential-bearing keys (password/token/server_info) before returning/logging."""
    forbidden = {"password", "token", "secret", "server_info", "server-info"}
    return {k: v for k, v in payload.items() if k.lower() not in forbidden}


class UnavailableFluentBackend:
    """Honest stand-in returned in 'auto' mode when ansys-fluent-core is missing.

    Never fabricates solver connections or results.
    """

    def __init__(self, reason: str = "ansys-fluent-core is not installed in this Python environment.") -> None:
        self.connected = False
        self.reason = reason

    @property
    def backend_name(self) -> str:
        return "unavailable"

    @property
    def backend_status(self) -> str:
        return "unavailable"

    def _raise(self) -> NoReturn:
        raise BackendUnavailableError("fluent_unavailable", self.reason)

    def connect(self, *, dimension: int | None = None, processor_count: int | None = None,
                work_dir: Path | None = None) -> dict[str, Any]:
        self._raise()

    def execution_identity(self) -> dict[str, Any]:
        self._raise()

    def disconnect(self) -> dict[str, Any]:
        self.connected = False
        return {"connected": False, "backend": self.backend_name}

    def read_state(self) -> dict[str, Any]:
        self._raise()

    def checkpoint(self, label: str) -> str:
        self._raise()

    def solve_plan(self, plan: CompiledTransactionPlan, control: SolveControl) -> dict:
        self._raise()

    def apply_plan(self, plan: CompiledTransactionPlan, check: Callable[[], None]) -> None:
        self._raise()

    def source_checkpoint(self, label: str, *, check: Callable[[], None]) -> str:
        self._raise()

    def readback(self, keys: list[str]) -> dict[str, Any]:
        self._raise()

    def rollback(self, checkpoint_ref: str, *, check: Callable[[], None]) -> dict[str, Any]:
        return {"verified": False, "error": self.reason, "error_code": "fluent_unavailable"}

    def save_case_data(self, final_dir: Path) -> tuple[Path, Path]:
        self._raise()

    def initialize(self, method: str = "hybrid", *, check: Callable[[], None]) -> dict[str, Any]:
        self._raise()

    def reload_case_data(self, cas_path: Path, dat_path: Path, *, check: Callable[[], None]) -> dict[str, Any]:
        self._raise()


class PyFluentBackend:
    """Owned-session PyFluent 24.2 SP0 backend with isolated cwd and verified HDF5 checkpoints.

    Safety guarantees:
    - Uses `dimension=` (not deprecated `version=`) and `solver.settings.*`.
    - Directs Fluent `cwd` to `<work_dir>/_fluent_cwd` so `cleanup-fluent-*.bat` never pollutes repo root.
    - `apply_plan()` consumes ordered compiler operations, never raw patches.
    - `readback()` queries live solver settings directly instead of echoing `_shadow_state`.
    - `checkpoint()` records file SHA-256 + state snapshot; `rollback()` verifies hashes, catches errors,
      and restores `_shadow_state` only after `read_case_data` succeeds.
    - Strips any password/token/server-info fields from returned dicts.
    """

    def __init__(
        self,
        *,
        dimension: int = 3,
        precision: str = "double",
        processor_count: int = 2,
        product_version: str = "24.2.0",
        work_dir: str | Path | None = None,
        start_timeout: int = 120,
        launcher: Callable[..., Any] | None = None,
    ) -> None:
        if dimension not in (2, 3):
            raise ValueError(f"dimension must be 2 or 3, got {dimension!r}")
        self.dimension = dimension
        self.precision = precision
        self.processor_count = max(1, int(processor_count))
        self.product_version = product_version
        self.start_timeout = int(start_timeout)
        self._explicit_work_dir = Path(work_dir).resolve() if work_dir is not None else None
        self._launcher = launcher
        self._lifetime = SessionLifetime()
        self._session: Any = None
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._owned_cwd: Path | None = None
        self._checkpoints: dict[str, tuple[Path, Path, dict[str, Any], str, str]] = {}
        self._shadow_state: dict[str, Any] = {}
        self._empty_checkpoint: str | None = None
        self._receipt: dict[str, Any] = {}
        self.connected = False

    @property
    def backend_name(self) -> str:
        return f"pyfluent-{self.product_version}"

    @property
    def backend_status(self) -> str:
        if self._launcher is not None or _has_pyfluent():
            return "available"
        return "unavailable"

    def _ensure_work_dir(self) -> Path:
        if self._owned_cwd is not None:
            return self._owned_cwd
        if self._explicit_work_dir is not None:
            cwd = self._explicit_work_dir / "_fluent_cwd"
            cwd.mkdir(parents=True, exist_ok=True)
            self._owned_cwd = cwd
            return cwd
        self._temp_dir = tempfile.TemporaryDirectory(prefix="omp-fluent-cwd-", ignore_cleanup_errors=True)
        self._owned_cwd = Path(self._temp_dir.name)
        return self._owned_cwd

    def _require_session(self) -> Any:
        if not self.connected or self._session is None:
            raise RuntimeError("PyFluentBackend is not connected.")
        return self._session

    def connect(self, *, dimension: int | None = None, processor_count: int | None = None,
                work_dir: Path | None = None) -> dict[str, Any]:
        if self.connected and self._session is not None:
            return _sanitize_server_info(
                {
                    "connected": True,
                    "backend": self.backend_name,
                    "dimension": self.dimension,
                    "cwd": str(self._owned_cwd) if self._owned_cwd else None,
                    "reused": True,
                }
            )
        if dimension is not None:
            if type(dimension) is not int or dimension not in (2, 3):
                raise ValueError("Expected 2D or 3D solver")
            self.dimension = dimension
        if processor_count is not None:
            if type(processor_count) is not int or processor_count < 1:
                raise ValueError("Positive processor count required")
            self.processor_count = processor_count
        if work_dir is not None:
            self._explicit_work_dir = work_dir.resolve()
        if self._launcher is None and not _has_pyfluent():
            raise BackendUnavailableError(
                "fluent_unavailable",
                "ansys-fluent-core is not installed; install with `pip install -e .[fluent]`.",
            )
        launch_fn = self._launcher
        if launch_fn is None:
            import ansys.fluent.core as pyfluent  # type: ignore[import-not-found]

            launch_fn = pyfluent.launch_fluent

        def launch_owned(**options):
            try:
                return launch_fn(**options)
            except Exception as exc:
                # SDK exceptions can include the command, server-info and tokens.
                raise RuntimeError('external_launch_unverified:' + type(exc).__name__) from None

        cwd = self._ensure_work_dir()
        with _LAUNCH_CWD_LOCK, contextlib.chdir(cwd):
            self._session = self._lifetime.launch(launch_owned,
                dimension=self.dimension,
                precision=self.precision,
                processor_count=self.processor_count,
                mode="solver",
                ui_mode="no_gui_or_graphics",
                start_transcript=False,
                cwd=str(cwd),
                start_timeout=self.start_timeout,
                product_version=self.product_version,
            )
        self.connected = True
        return _sanitize_server_info(
            {
                "connected": True,
                "backend": self.backend_name,
                "dimension": self.dimension,
                "precision": self.precision,
                "processor_count": self.processor_count,
                "cwd": str(cwd),
            }
        )

    def execution_identity(self) -> dict[str, Any]:
        """Observe the live SP0 build and the owned session's launch parameters."""
        session = self._require_session()
        try:
            version = session.get_fluent_version().value
            build = session.application_runtime.get_build_info().build_id
            healthy = session.health_check.is_serving
        except AttributeError as exc:
            raise ValueError('Missing Fluent build or health information') from exc
        valid_build = ((type(build) is int and build > 0)
                       or (isinstance(build, str) and build == build.strip()
                           and build.lower() not in {'', 'unknown', 'unavailable', 'none', '0'}))
        if (not valid_build or healthy is not True or version != '24.2.0' or version != self.product_version
                or type(self.dimension) is not int or self.dimension not in (2, 3)
                or type(self.processor_count) is not int or self.processor_count <= 0):
            raise ValueError('Invalid Fluent build or health information')
        return dict(build_id=str(build), product_version=version, dimension=self.dimension,
                    cores=self.processor_count, mode='solver')

    def close_session(self, *, wait=15):
        session = self._session
        self._session = None
        self.connected = False
        if session is None:
            # Empty-baseline rollback may already have closed this exact session.
            last = getattr(self._lifetime, 'exposure', None)
            exited = bool(last and last.fact['state'] == 'exited')
            return dict(exited=exited, exit_requested=False, exit_acknowledged=False,
                        process_state='exited' if exited else 'unknown')
        return self._lifetime.close(session, wait=wait)

    def disconnect(self) -> dict[str, Any]:
        result = self.close_session()
        result.pop('exit_proof', None)  # PID observations stay on the trusted local side.
        if self._temp_dir is not None:
            try:
                self._temp_dir.cleanup()
            except Exception:  # noqa: BLE001
                pass
            self._temp_dir = None
        self._owned_cwd = None
        self._shadow_state.clear()
        self._receipt.clear()
        self._checkpoints.clear()
        self._empty_checkpoint = None
        return {"connected": False, "backend": self.backend_name, **result}

    def read_state(self) -> dict[str, Any]:
        keys = ["turbulence_model", "energy_enabled", "iterations"]
        group = self._shadow_state.get('boundary_group')
        if group:
            keys.append('boundary')
            if group != 'wall':
                keys.append('velocity_m_s' if group == 'velocity_inlet' else 'mass_flow_kg_s')
        if 'thermal_boundary' in self._shadow_state:
            keys.extend(('thermal_boundary', 'heat_flux_w_m2'))
        return self.readback(keys)

    def _read_setting(self, session, key):
        if key == "turbulence_model":
            visc = session.settings.setup.models.viscous
            model = visc.model.get_state()
            if model not in ('k-omega', 'k-epsilon'):
                return model if isinstance(model, str) and model.strip() else None
            sub = getattr(visc, model.replace('-', '_') + '_model').get_state()
            if not isinstance(sub, str) or not sub.strip():
                return None
            return "sst-k-omega" if (model, sub) == ("k-omega", "sst") else f"{model}-{sub}"
        if key == "energy_enabled":
            value = session.settings.setup.models.energy.enabled.get_state()
            return value if type(value) is bool else None
        if key == "iterations":
            value = session.settings.solution.run_calculation.iter_count.get_state()
            return value if type(value) is int and value > 0 else None
        if key == 'solution_available':
            value = session.application_runtime.is_solution_data_available()
            return value if type(value) is bool else None
        if key in _RELAXATION_KEYS:
            state = session.settings.solution.controls.under_relaxation.get_state()
            return _relaxation(state, _RELAXATION_KEYS[key])
        if key not in {'boundary', 'thermal_boundary', 'velocity_m_s', 'mass_flow_kg_s', 'heat_flux_w_m2'}:
            return None

        # Locators select the object; only native enumeration proves it still exists.
        thermal = key in {'thermal_boundary', 'heat_flux_w_m2'}
        name = self._shadow_state.get('thermal_boundary' if thermal else 'boundary')
        kind = 'wall' if thermal else self._shadow_state.get('boundary_group')
        if not name or kind not in _BOUNDARY_GROUPS.values():
            return None
        if ((key == 'velocity_m_s' and kind != 'velocity_inlet')
                or (key == 'mass_flow_kg_s' and kind != 'mass_flow_inlet')):
            return None
        observed, node = _boundary_node(session, kind, name)
        if key in {'boundary', 'thermal_boundary'}:
            return observed
        value = node.get_state()
        return value if is_finite_number(value) else None

    def _read_live_keys(self, session: Any, keys: list[str]) -> dict[str, Any]:
        """Read observed settings, verified files and the latest operation's evidence."""
        result: dict[str, Any] = {}
        for k in keys:
            if k in {'source_sha256', 'data_sha256'}:
                path = self._shadow_state.get(k.removesuffix('_sha256') + '_path')
                result[k] = _sha256_file(Path(path)) if path else None
                if k == 'source_sha256' and 'native_check' in self._receipt:
                    result['native_check'] = copy.deepcopy(self._receipt['native_check'])
            elif k == 'regional_topology_verified':
                result.update(copy.deepcopy(self._receipt.get('regional', {})))
                result.setdefault(k, None)
            elif k in {'regional_settings_verified', 'regional_case_reloaded'}:
                result[k] = self._receipt.get('regional', {}).get(k)
            elif k in {'setup_verified', 'stages_verified', 'final_verified'}:
                result[k] = self._receipt.get(k)
            elif k in {"cell_zones", "boundary_zones"}:
                if k not in result:
                    result.update(self._read_zone_topology(session))
            else:
                try:
                    result[k] = self._read_setting(session, k)
                except (AttributeError, LookupError, TypeError, ValueError):
                    result[k] = None
        return result

    def _checkpoints_dir(self) -> Path:
        if self._explicit_work_dir is not None:
            return (self._explicit_work_dir / "solve" / "checkpoints").resolve()
        cwd = self._ensure_work_dir()
        return (cwd / "checkpoints").resolve()

    def checkpoint(self, label: str) -> str:
        session = self._require_session()
        raw_label = str(label)
        if not raw_label or ".." in raw_label or "/" in raw_label or "\\" in raw_label:
            raise ValueError(f"Invalid checkpoint label (path traversal forbidden): {raw_label!r}")
        ckpt_dir = self._checkpoints_dir()
        ckpt_dir.mkdir(parents=True, exist_ok=True)
        safe_label = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in raw_label).strip(".")
        if not safe_label:
            raise ValueError(f"Invalid checkpoint label: {raw_label!r}")
        stem = (ckpt_dir / safe_label).resolve()
        if not stem.is_relative_to(ckpt_dir):
            raise ValueError(f"Checkpoint path escapes checkpoints directory: {raw_label!r}")
        session.settings.file.write_case_data(file_name=str(stem))
        cas = stem.with_suffix(".cas.h5")
        dat = stem.with_suffix(".dat.h5")
        if not cas.is_file() or not dat.is_file() or cas.stat().st_size == 0 or dat.stat().st_size == 0:
            raise RuntimeError(f"Checkpoint write did not produce non-empty files for {safe_label!r}.")
        cas_sha = _sha256_file(cas)
        dat_sha = _sha256_file(dat)
        ref = f"pyfluent-ckpt-{safe_label}"
        saved_state = copy.deepcopy(self._shadow_state)
        self._checkpoints[ref] = (cas, dat, saved_state, cas_sha, dat_sha)
        # Persist sidecar metadata so rollback survives process restarts.
        meta_path = ckpt_dir / f"{safe_label}.ckpt.json"
        meta_payload = {
            "schema_version": 1,
            "checkpoint_ref": ref,
            "cas_name": cas.name,
            "dat_name": dat.name,
            "cas_sha256": cas_sha,
            "dat_sha256": dat_sha,
            "shadow_state": saved_state,
        }
        meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return ref

    @staticmethod
    def _read_zone_topology(session: Any, *, fluid_only=False) -> dict[str, Any]:
        setup = session.settings.setup

        def zones(parent):
            state = parent.get_state()
            if not isinstance(state, dict):
                raise ValueError("Zone topology unavailable")
            found = {}
            for kind, group in state.items():
                if kind == 'interior' or not isinstance(group, dict):
                    continue
                collection = getattr(parent, kind, None)
                if not hasattr(collection, 'get_object_names'):
                    if group:
                        raise ValueError("Zone topology group unavailable")
                    continue
                names = collection.get_object_names()
                if (not isinstance(names, (list, tuple)) or len(names) != len(group)
                        or any(not isinstance(n, str) or not n.strip() for n in names)
                        or set(names) != group.keys() or found.keys() & group.keys()):
                    raise ValueError("Inconsistent zone topology")
                found.update(dict.fromkeys(names, kind.replace('_', '-')))
            return found

        cells = zones(setup.cell_zone_conditions)
        if not cells:
            raise ValueError("Cell topology unavailable")
        if fluid_only and any(kind != 'fluid' for kind in cells.values()):
            raise ValueError("Expected only fluid cell zones")
        return {"cell_zones": sorted(cells), "boundary_zones": zones(setup.boundary_conditions)}

    def source_checkpoint(self, label: str, *, check: Callable[[], None]) -> str:
        # An empty owned solver has no case-data pair to save. Never infer emptiness from a read error.
        session = self._require_session()
        valid = session.scheme.eval('(case-valid?)')
        if valid is True:
            check()
            return self.checkpoint(label)
        if valid is not False or self._shadow_state or session.settings.file.read_data.is_active() is not False:
            raise ValueError('Cannot establish empty solver baseline')
        self._empty_checkpoint = f"empty-owned:{label}"
        return self._empty_checkpoint

    def build_mesh(self, plan, root, guard):
        from .meshing import generate
        if self.connected:
            raise ValueError('independent_meshing_session_required')
        return generate(plan, root, guard, self._read_zone_topology)

    def _load(self, plan: CompiledTransactionPlan, check: Callable[[], None]) -> None:
        session = self._require_session()
        op = plan.ops[0]
        params = op.params
        path = Path(params['source_path'])
        if self.dimension != params['dimension'] or _sha256_file(path) != params['sha256']:
            raise ValueError('Source hash or dimension changed before loading')
        state = {'source_path': str(path), 'source_kind': op.op_type.removeprefix('load_')}
        if op.op_type == 'load_mesh':
            check()
            session.settings.file.read_mesh(file_name=str(path))
        elif op.op_type == 'load_case':
            check()
            session.settings.file.read_case(file_name=str(path))
        else:
            data = path.with_name(path.name[:-7] + '.dat.h5')
            if _sha256_file(data) != params['data_sha256']:
                raise ValueError('Data hash changed before restart')
            spec = plan.spec_ir.extras
            validate_pair(path, data, spec if spec.get('execution') == 'regional_solve'
                          else dict(spec, fluid=spec['material_spec']))
            check()
            session.settings.file.read_case_data(file_name=str(path))
            if session.application_runtime.is_solution_data_available() is not True:
                raise ValueError('Missing restart solution')
            state['data_path'] = str(data)
        self._shadow_state = state
        check()
        from .meshing import checked_mesh_import
        # Fluent's transcript callback can outlive transcript.stop() briefly. Keep the
        # file in the owned session directory; deleting a TemporaryDirectory here can
        # race that callback on Windows and roll back an otherwise valid mesh load.
        with tempfile.NamedTemporaryFile(dir=self._ensure_work_dir(), prefix='native-check-',
                                         suffix='.trn', delete=False) as stream:
            check_path = Path(stream.name)
        self._receipt['native_check'], conversion = checked_mesh_import(
            session, self.dimension, params.get('scale_factor'), check_path, check)
        if conversion is not None:
            self._receipt['native_check']['coordinate_scale'] = conversion
        self._receipt['native_check']['transcript'] = check_path.read_bytes().decode('ascii', errors='replace')
        if plan.spec_ir.schema_version != 3:
            expected = plan.expected_readback
            expected['boundary_zones'].update(params.get('pre_convert_zones', {}))
            for key, actual in self._read_zone_topology(session, fluid_only=True).items():
                if actual != expected[key]:
                    raise ValueError(f'Loaded {key} does not match frozen bindings: {actual}')

    def solve_plan(self, plan: CompiledTransactionPlan, control: SolveControl) -> dict[str, Any]:
        session = self._require_session()
        self._receipt = {}
        control()
        host = control.host
        identity = self.execution_identity()
        if any(identity[k] != host.get(k) for k in ('product_version', 'build_id')):
            raise ValueError('Fluent build or health differs from the bound host')
        if self._explicit_work_dir is None:
            raise ValueError('A bound run directory is required')
        if plan.spec_ir.execution == 'regional_setup':
            from .regional import setup_case
            self._load(plan, control)
            regional = setup_case(session, plan, self._explicit_work_dir, control, self._receipt['native_check'])
            if scan_non_finite(regional):
                raise ValueError('nonfinite_regional_settings')
            self._receipt['regional'] = copy.deepcopy(regional)
            return regional

        stages = []
        resume = control.resume
        count = plan.expected_readback['stages_verified']
        if resume is not None:
            settings = plan.ops[1].params
            methods, stages = resume['methods'], resume['stages']
            if 'udf' in settings:
                from omp_platform.tx.udf import verify_library
                verify_library(self._explicit_work_dir, plan.spec_ir.extras, methods['udf_build'])
            ref = resume['resume_ref']
            if not confirmed_rollback(ref, self.rollback(ref, check=control)):
                raise ValueError('resume_checkpoint_failed')
            if 'interface_walls' in methods:
                settings['interface_walls'] = methods['interface_walls']
                if 'regional' in settings:
                    settings['regional']['interface_walls'] = methods['interface_walls']
                    settings['regional']['continuity_signs'] = methods.get('continuity_signs', {})
            if not methods.get('settings_audit'):
                raise ValueError('missing_resume_settings_baseline')
            verify_settings(session, settings, methods, 'restore')
            if len(stages) != resume['stage']:
                raise ValueError('resume_stage_mismatch')
            control()
            control.restored()
        for op in plan.ops:
            if resume is not None and op.order < 30 + resume['stage']:
                continue
            control()
            params = op.params
            if op.op_type.startswith('load_'):
                self._load(plan, control)
            elif op.op_type == 'regional_setup':
                from .regional import setup_case
                settings = params
                regional = setup_case(session, plan, self._explicit_work_dir, control, self._receipt['native_check'])
                settings = dict(settings, interface_walls=regional['interface_walls'])
                if 'regional' in settings:
                    settings = dict(settings, regional=dict(
                        settings['regional'],
                        interface_walls=regional['interface_walls'],
                        continuity_signs=regional.get('continuity_signs', {}),
                    ))
            elif op.op_type in {'configure_flow', 'verify_setup'}:
                settings = params
                if op.op_type == 'verify_setup' and settings.get('allowed_transitions'):
                    self._receipt['restart_transitions'] = apply_restart_transitions(session, settings, guard=control)
                if 'prior_conditions' in settings:
                    configure_flow(session, dict(settings, conditions=settings['prior_conditions']), write=False)
                configure_flow(session, settings, guard=control,
                               write=op.op_type == 'configure_flow' or 'prior_conditions' in settings)
            elif op.op_type == 'verify_species':
                from .steady import _mixture_species_names
                mix = session.settings.setup.materials.mixture[settings['material']['name']]
                if _mixture_species_names(mix) != params['species']:
                    raise ValueError('Unexpected live mixture species order')
            elif op.op_type == 'setup_numerics':
                methods = numerics(session, params, guard=control)
                methods['native_check'] = self._receipt['native_check']
                if self._receipt.get('restart_transitions'):
                    methods['restart_transitions'] = list(self._receipt['restart_transitions'])
                if 'regional' in settings:
                    methods.update(regional)
                verify_settings(session, settings, methods, 'post_model_setup')
            elif op.op_type == 'initialize':
                self.initialize(params['method'], check=control)
                if session.application_runtime.is_solution_data_available() is not True:
                    raise ValueError('Initialization produced no solution')
            elif op.op_type == 'set_relaxation':
                name, value = params['name'], params['value']
                before = self.readback([name])[name]
                if before is None or before == value:
                    raise ValueError('Missing or unchanged relaxation baseline')
                control()
                ref = self.checkpoint(f'{control.tx_id}-initial-relaxation')
                self._set_relaxation(name, value, control)
                observed = self.readback([name])[name]
                if observed != value:
                    raise ValueError('Relaxation readback mismatch')
                methods['adjustment'] = dict(checkpoint=ref, name=name, before=before, observed=observed)
            elif op.op_type == 'solve_stage':
                index = len(stages)
                control.configure(index)
                (self._explicit_work_dir / 'solve').mkdir(exist_ok=True)
                if (not control.segmented and stages and params.get('time_mode') == 'transient'
                        and settings['physics']['time_mode'] == 'steady'):
                    control()
                    stages[-1]['handoff_checkpoint'] = self.checkpoint(f'{control.tx_id}-steady-handoff')
                apply_stage(session, params, settings=settings, methods=methods, guard=control)
                last_stage = index + 1 == count
                verify_settings(session, settings, methods, f'stage_{index}_start', params=params, final=last_stage)
                if params.get('time_step_s') is not None and params.get('num_time_steps') is not None:
                    io = transient_io(session, settings, methods, control)
                    stages.append(control.transient(index, settings, methods, stages, io))
                elif params.get('monitor'):
                    control()
                    control.configured(index, methods, stages)
                    stages.append(monitored_stage(session, settings, index, control, methods, stages))
                else:
                    history = self._explicit_work_dir / 'solve' / f'stage-{index}.trn'
                    stages.append(run_stage(session, params, history, guard=control))
                    verify_settings(session, settings, methods, f'stage_{index}_end', final=last_stage)
            elif op.op_type == 'save_verify':
                final = control.final_directory()
                final.mkdir(parents=True, exist_ok=False)
                control()
                case, data = self.save_case_data(final)
                if 'regional' in settings:
                    from .regional import _topology
                    topology, _, face_spans = _topology(case, plan.spec_ir.source, settings)
                    if topology != methods['regional_topology']:
                        raise ValueError('regional_final_topology_changed')
                    pair = validate_pair(case, data, plan.spec_ir.extras)
                else:
                    pair = validate_pair(case, data, {**plan.spec_ir.extras, 'fluid': settings['material']})
                control()
                conversion = methods['native_check'].get('coordinate_scale')
                volume = any(m['kind'] == 'volume' for m in (settings.get('measurements') or {}).values())
                if 'udf' in settings:
                    from .regional_udf import fresh_session
                    session = fresh_session(self, plan, methods, control)
                elif conversion or volume:
                    from .regional_udf import restart_solver
                    session = restart_solver(self, plan, control)
                control()
                session.settings.file.read_case_data(file_name=str(case))
                if session.application_runtime.is_solution_data_available() is not True:
                    raise ValueError('Reload failed')
                if conversion or volume:
                    methods['fresh_solver_reload'] = True
                if conversion:
                    from .meshing import capture_mesh_check, verify_scaled_grid
                    path = self._ensure_work_dir() / 'reload-grid-check.trn'
                    capture_mesh_check(session, path)
                    conversion['reload_transcript'] = path.read_bytes().decode('ascii', errors='replace')
                    verify_scaled_grid(methods['native_check'], self.dimension)
                verify_settings(session, settings, methods, 'final_reload', final=True)
                if 'udf' in settings:
                    from omp_platform.tx.udf import verify_reload
                    methods['udf_fresh_session'] = True
                    verify_reload(self._explicit_work_dir, plan.spec_ir.extras, methods)
                control()
                actual = methods['settings_audit'][-1]['controls']['discretization']
                last = plan.ops[-2].params
                if any(actual.get(k) != v for k, v in last['discretization'].items()):
                    raise ValueError('final_discretization_mismatch')
                methods['discretization'] = actual
                if 'turbulent_schmidt' in settings['physics']:
                    methods['reloaded_sct'] = session.rp_vars('species/sct')
                if settings['physics'].get('enhanced_wall'):
                    methods['reloaded_wall'] = session.settings.setup.models.viscous.near_wall_treatment.wall_treatment.get_state()
                if 'adjustment' in methods:
                    key = methods['adjustment']['name']
                    methods['adjustment']['reloaded'] = self.readback([key])[key]
                    if not any(key in item['change'] for item in methods.get('recoveries', ())):
                        if methods['adjustment']['reloaded'] != methods['adjustment']['observed']:
                            raise ValueError('Relaxation changed on reload')
                recovered = {}
                for item in methods.get('recoveries', []):
                    recovered.update(item['change'])
                if recovered:
                    methods['reloaded_recovery'] = self.readback(list(recovered))
                    if methods['reloaded_recovery'] != recovered:
                        raise ValueError('recovered_control_changed_on_reload')
                methods['relaxation_before_solve'] = methods.pop('relaxation')
                fluxes = surface_fluxes(session, settings, guard=control)
                if settings.get('measurements'):
                    from .measurements import evaluate_measurements
                    from omp_platform.tx.measurements import measurement_contract, verify_measurement_receipt
                    targets = settings['measurements']
                    methods['measurements'] = evaluate_measurements(session, targets)
                    methods['measurement_units'] = {k: measurement_contract(v)[1] for k, v in targets.items()}
                    verify_measurement_receipt(targets, methods)
                if 'regional' in settings and settings['physics'].get('energy', True):
                    from omp_platform.post.regional_balance import check_face_heat
                    methods['cff_heat_w'] = check_face_heat(face_spans, data, settings['regional'], fluxes)
                observed = dict(setup_verified=True, stages_verified=len(stages), final_verified=True)
                receipt = dict(schema_version=plan.spec_ir.schema_version, reloaded=True, finite_ok=True, **observed,
                               pair=pair, stages=stages, fluxes=fluxes, methods=methods,
                               cas_sha256=_sha256_file(case), dat_sha256=_sha256_file(data))
                if stages[-1].get('transient_storage'):
                    receipt['transient_storage'] = stages[-1]['transient_storage']
                if scan_non_finite(receipt):
                    raise ValueError('nan_or_inf')
                self._receipt = observed
                return receipt
            else:
                raise ValueError(f'Unknown execution operation: {op.op_type}')
        raise ValueError('Missing terminal solve operation')

    def _set_relaxation(self, name, value, check):
        group = self._require_session().settings.solution.controls.under_relaxation
        key = _RELAXATION_KEYS[name]
        state = group.get_state()
        before = _relaxation(state, key)
        if before is None or before == value or not all(map(is_finite_number, state.values())):
            raise ValueError('Missing or unchanged relaxation baseline')
        expected = {**state, key: value}
        check()
        group.set_state({key: value})
        observed = group.get_state()
        if observed != expected or not all(map(is_finite_number, observed.values())):
            raise ValueError('Relaxation readback mismatch')

    def apply_plan(self, plan: CompiledTransactionPlan, check: Callable[[], None]) -> None:
        session = self._require_session()
        for op in plan.ops:
            params = op.params
            if op.op_type in {'load_mesh', 'load_case', 'load_case_data'}:
                if len(plan.ops) != 1:
                    raise ValueError('A solution schedule requires solve_plan')
                self._load(plan, check)
                return
            elif op.op_type == "set_relaxation":
                self._set_relaxation(params['name'], params['value'], check)
                return
            elif op.op_type == "setup_energy":
                check()
                session.settings.setup.models.energy.enabled.set_state(params["enabled"])
            elif op.op_type == "setup_turbulence":
                tm = params["model"]
                visc = session.settings.setup.models.viscous
                check()
                if tm == "laminar":
                    visc.model.set_state("laminar")
                elif tm == "k-epsilon-realizable":
                    visc.model.set_state("k-epsilon")
                    check()
                    visc.k_epsilon_model.set_state("realizable")
                elif tm == "sst-k-omega":
                    visc.model.set_state("k-omega")
                    check()
                    visc.k_omega_model.set_state("sst")
                else:
                    raise ValueError(f"Unsupported turbulence model: {tm}")
            elif op.op_type in _BOUNDARY_GROUPS and op.boundary is not None:
                kind = _BOUNDARY_GROUPS[op.op_type]
                name, node = _boundary_node(session, kind, op.boundary)
                value, = params.values()
                check()
                node.set_state(value)
                if kind == 'wall':
                    self._shadow_state['thermal_boundary'] = name
                    if 'thermal_boundary' in plan.normalized_patch:
                        continue
                self._shadow_state.update(boundary=name, boundary_group=kind)
            elif op.op_type == "run_iterations":
                check()
                session.settings.solution.run_calculation.iterate(iter_count=params["iterations"])

            else:
                raise ValueError(f"Unsupported operation: {op.op_type}")

    def switch_to_solver(self) -> dict[str, Any]:
        session = self._require_session()
        if hasattr(session, "switch_to_solver") and callable(session.switch_to_solver):
            new_session = session.switch_to_solver()
            if new_session is not None:
                self._session = new_session
            return {"mode": "solver", "switched": True}
        return {"mode": "solver", "switched": False, "note": "already_in_solver_mode"}

    def initialize(self, method: str = "hybrid", *, check: Callable[[], None]) -> dict[str, Any]:
        session = self._require_session()
        init_obj = session.settings.solution.initialization
        m = str(method).strip().lower()
        if m in {"hybrid", "fmg"}:
            check()
            init_obj.hybrid_initialize()
            if m == "fmg":
                fmg = getattr(init_obj, "fmg", None)
                action = fmg.fmg_initialize if hasattr(fmg, "fmg_initialize") else init_obj.fmg_initialize
                check()
                action()
        elif m == "standard":
            check()
            init_obj.standard_initialize()
        else:
            raise ValueError(f"Unsupported initialization method: {method!r}")
        return {"initialized": True, "method": m}

    def interrupt(self) -> dict[str, Any]:
        session = self._require_session()
        rc = session.settings.solution.run_calculation
        if hasattr(rc, "interrupt") and callable(rc.interrupt):
            rc.interrupt()
            return {"interrupted": True}
        return {"interrupted": False, "reason": "interrupt_not_supported_by_session"}

    def readback(self, keys: list[str]) -> dict[str, Any]:
        session = self._require_session()
        # Query live solver directly — never echo _shadow_state as proof of apply.
        return self._read_live_keys(session, keys)

    def _load_disk_checkpoint(self, checkpoint_ref: str) -> tuple[Path, Path, dict[str, Any], str, str] | None:
        prefix = "pyfluent-ckpt-"
        if not checkpoint_ref.startswith(prefix):
            return None
        safe_label = checkpoint_ref[len(prefix) :]
        if not safe_label or ".." in safe_label or "/" in safe_label or "\\" in safe_label:
            return None
        ckpt_dir = self._checkpoints_dir()
        meta_path = (ckpt_dir / f"{safe_label}.ckpt.json").resolve()
        if not meta_path.is_relative_to(ckpt_dir) or not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            cas = (ckpt_dir / str(meta["cas_name"])).resolve()
            dat = (ckpt_dir / str(meta["dat_name"])).resolve()
            if not cas.is_relative_to(ckpt_dir) or not dat.is_relative_to(ckpt_dir):
                return None
            return (
                cas,
                dat,
                dict(meta.get("shadow_state") or {}),
                str(meta["cas_sha256"]),
                str(meta["dat_sha256"]),
            )
        except Exception:  # noqa: BLE001
            return None

    def rollback(self, checkpoint_ref: str, *, check: Callable[[], None]) -> dict[str, Any]:
        session = self._require_session()
        if self._empty_checkpoint and checkpoint_ref == self._empty_checkpoint:
            check()
            result = self.disconnect()
            return {"verified": bool(result["exited"]), "checkpoint_ref": checkpoint_ref}
        target = self._checkpoints.get(checkpoint_ref) or self._load_disk_checkpoint(checkpoint_ref)
        if target is None:
            return {"verified": False, "error": f"missing checkpoint {checkpoint_ref}"}
        cas, dat, saved_state, cas_sha, dat_sha = target
        if not cas.is_file() or not dat.is_file():
            return {"verified": False, "error": f"checkpoint files missing for {checkpoint_ref}"}
        if cas.stat().st_size == 0 or dat.stat().st_size == 0:
            return {"verified": False, "error": f"checkpoint files empty for {checkpoint_ref}"}
        if _sha256_file(cas) != cas_sha or _sha256_file(dat) != dat_sha:
            return {"verified": False, "error": f"checkpoint hash mismatch for {checkpoint_ref}"}
        check()
        try:
            session.settings.file.read_case_data(file_name=str(cas))
        except Exception as exc:  # noqa: BLE001
            return {"verified": False, "error": f"read_case_data failed: {exc}"}
        if session.application_runtime.is_solution_data_available() is not True:
            return {'verified': False, 'error': 'missing_solution_after_restore'}
        self._shadow_state = copy.deepcopy(saved_state)
        self._receipt.clear()
        return {
            "verified": True,
            "checkpoint_ref": checkpoint_ref,
            "cas_path": str(cas),
            "dat_path": str(dat),
        }

    def save_case_data(self, final_dir: Path) -> tuple[Path, Path]:
        session = self._require_session()
        final_dir.mkdir(parents=True, exist_ok=True)
        stem = final_dir / "final"
        session.settings.file.write_case_data(file_name=str(stem))
        return final_dir / "final.cas.h5", final_dir / "final.dat.h5"

    def reload_case_data(self, cas_path: Path, dat_path: Path, *, check: Callable[[], None]) -> dict[str, Any]:
        session = self._require_session()
        try:
            evidence = validate_pair(cas_path, dat_path)
        except (OSError, KeyError, ValueError, IndexError) as exc:
            return {'reloaded': False, 'finite_ok': False, 'error': str(exc)}
        check()
        session.settings.file.read_case_data(file_name=str(cas_path))
        valid = session.application_runtime.is_solution_data_available() is True
        return {'reloaded': valid, 'finite_ok': valid, 'finite_check': 'hdf5_verified', 'pair': evidence}
