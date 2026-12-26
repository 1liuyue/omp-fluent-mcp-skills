"""Lazy-loaded, session-isolated live PyFluent backend for Ansys Fluent 24.2 SP0."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import importlib.util
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

_LAUNCH_CWD_LOCK = threading.Lock()


from omp_platform.tx.case_spec_ir import LIVE_PYFLUENT_PATCH_KEYS, CompiledTransactionPlan
from omp_platform.post.cff_pair import validate_pair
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
from .transient_runner import run_transient_stage

_RELAXATION_KEYS = {'urf_pressure': 'pressure', 'urf_momentum': 'mom'}


class BackendUnavailableError(RuntimeError):
    """Raised when live PyFluent backend is requested without ansys-fluent-core installed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


_SUPPORTED_PATCH_KEYS = LIVE_PYFLUENT_PATCH_KEYS


def _require_live_physics(plan: CompiledTransactionPlan) -> None:
    if plan.spec_ir.extras.get('vof'):
        raise BackendUnavailableError('vof_phase_binding_unverified',
                                      'SP0 VOF iteration is unqualified. Initialization evidence covers zero iterations only.')


def _has_pyfluent() -> bool:
    try:
        return importlib.util.find_spec("ansys.fluent.core") is not None
    except (ModuleNotFoundError, ValueError):
        return False


def _sanitize_server_info(payload: dict[str, Any]) -> dict[str, Any]:
    """Strip any credential-bearing keys (password/token/server_info) before returning/logging."""
    forbidden = {"password", "token", "secret", "server_info", "server-info"}
    return {k: v for k, v in payload.items() if k.lower() not in forbidden}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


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

    def _raise(self) -> None:
        raise BackendUnavailableError("fluent_unavailable", self.reason)

    def connect(self, *, dimension: int | None = None, processor_count: int | None = None,
                work_dir: Path | None = None) -> dict[str, Any]:
        self._raise()
        return {}

    def disconnect(self) -> dict[str, Any]:
        self.connected = False
        return {"connected": False, "backend": self.backend_name}

    def read_state(self) -> dict[str, Any]:
        self._raise()
        return {}

    def checkpoint(self, label: str) -> str:
        self._raise()
        return ""

    def solve_plan(self, plan: CompiledTransactionPlan, authorize_step: Any) -> None:
        self._raise()

    def apply_plan(self, plan: CompiledTransactionPlan) -> None:
        self._raise()

    def source_checkpoint(self, label: str) -> str:
        self._raise()
        return ""

    def readback(self, keys: list[str]) -> dict[str, Any]:
        self._raise()
        return {}

    def rollback(self, checkpoint_ref: str) -> dict[str, Any]:
        return {"verified": False, "error": self.reason, "error_code": "fluent_unavailable"}

    def save_case_data(self, final_dir: Path) -> tuple[Path, Path]:
        self._raise()
        return final_dir / "final.cas.h5", final_dir / "final.dat.h5"

    def reload_case_data(self, cas_path: Path, dat_path: Path) -> dict[str, Any]:
        self._raise()
        return {}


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

    @property
    def owned_cwd(self) -> Path | None:
        return self._owned_cwd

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

        cwd = self._ensure_work_dir()
        with _LAUNCH_CWD_LOCK, contextlib.chdir(cwd):
            self._session = launch_fn(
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

    def disconnect(self) -> dict[str, Any]:
        session = self._session
        self._session = None
        self.connected = False
        exited = False
        if session is not None:
            try:
                session.exit()
                exited = True
            except Exception:  # noqa: BLE001
                exited = False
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
        return {"connected": False, "backend": self.backend_name, "exited": exited}

    def read_state(self) -> dict[str, Any]:
        session = self._require_session()
        live = self._read_live_keys(session, ["turbulence_model"])
        out = copy.deepcopy(self._shadow_state)
        for k, v in live.items():
            if v is not None:
                out[k] = v
        return out

    @staticmethod
    def _get_bc_param(bc_obj: Any, attr_chain: tuple[str, ...]) -> Any:
        cur = bc_obj
        for attr in attr_chain:
            cur = getattr(cur, attr)
        return cur

    def _read_live_keys(self, session: Any, keys: list[str]) -> dict[str, Any]:
        """Query live solver settings directly; return None if a key cannot be verified live."""
        result: dict[str, Any] = {}
        boundary = self._shadow_state.get("boundary")
        thermal_boundary = self._shadow_state.get("thermal_boundary") or boundary
        for k in keys:
            if k == "turbulence_model":
                try:
                    visc = session.settings.setup.models.viscous
                    model = visc.model.get_state()
                    if model == "k-omega":
                        sub = visc.k_omega_model.get_state()
                        result[k] = "sst-k-omega" if sub == "sst" else f"k-omega-{sub}"
                    elif model == "k-epsilon":
                        sub = visc.k_epsilon_model.get_state() if hasattr(visc, "k_epsilon_model") else "standard"
                        result[k] = f"k-epsilon-{sub}"
                    else:
                        result[k] = model
                except Exception:  # noqa: BLE001
                    result[k] = None
            elif k == "energy_enabled":
                try:
                    result[k] = bool(session.settings.setup.models.energy.enabled.get_state())
                except Exception:  # noqa: BLE001
                    result[k] = None
            elif k == "iterations":
                try:
                    rc = session.settings.solution.run_calculation
                    result[k] = int(rc.iter_count.get_state()) if hasattr(rc, "iter_count") else None
                except Exception:  # noqa: BLE001
                    result[k] = None
            elif k == "velocity_m_s" and boundary:
                try:
                    bc = session.settings.setup.boundary_conditions.velocity_inlet[boundary]
                    inlet_mode(bc.momentum, 'velocity-inlet', boundary, write=False)
                    val = self._get_bc_param(bc, ("momentum", "velocity", "value")).get_state()
                    result[k] = float(val)
                except Exception:  # noqa: BLE001
                    result[k] = None
            elif k == "mass_flow_kg_s" and boundary:
                try:
                    bc = session.settings.setup.boundary_conditions.mass_flow_inlet[boundary]
                    inlet_mode(bc.momentum, 'mass-flow-inlet', boundary, write=False)
                    val = self._get_bc_param(bc, ("momentum", "mass_flow_rate", "value")).get_state()
                    result[k] = float(val)
                except Exception:  # noqa: BLE001
                    result[k] = None
            elif k == "heat_flux_w_m2" and thermal_boundary:
                try:
                    bc = session.settings.setup.boundary_conditions.wall[thermal_boundary]
                    val = self._get_bc_param(bc, ("thermal", "heat_flux", "value")).get_state()
                    result[k] = float(val)
                except Exception:  # noqa: BLE001
                    result[k] = None
            elif k in {"boundary", "thermal_boundary"}:
                result[k] = self._shadow_state.get(k)
            elif k in {"urf_momentum", "urf_pressure"}:
                result[k] = session.settings.solution.controls.under_relaxation.get_state()[_RELAXATION_KEYS[k]]
            elif k == 'solution_available':
                result[k] = session.application_runtime.is_solution_data_available()
            elif k == 'data_sha256':
                result[k] = _sha256_file(Path(self._shadow_state['data_path']))
            elif k == 'vof_checks_verified':
                result.update(self._receipt['vof_probe'])
            elif k == 'regional_topology_verified':
                result.update(self._receipt['regional'])
            elif k in {'regional_settings_verified', 'regional_case_reloaded', 'phase_assignment_verified',
                       'volume_fraction_patch_verified', 'phase_inventory_verified', 'zero_steps_verified'}:
                result[k] = self._receipt['regional'][k]
            elif k in {'setup_verified', 'stages_verified', 'final_verified'}:
                result[k] = self._receipt.get(k)
            elif k == "source_sha256":
                result[k] = _sha256_file(Path(self._shadow_state["source_path"]))
                if 'native_check' in self._receipt:
                    result['native_check'] = self._receipt['native_check']
            elif k in {"cell_zones", "boundary_zones"}:
                if k not in result:
                    result.update(self._read_zone_topology(session))
            else:
                result[k] = None
        return result

    def _checkpoints_dir(self) -> Path:
        if self._explicit_work_dir is not None:
            return (self._explicit_work_dir / "solve" / "checkpoints").resolve()
        cwd = self._ensure_work_dir()
        return (cwd / "checkpoints").resolve()

    def checkpoint(self, label: str) -> str:
        import json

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
    def _read_zone_topology(session: Any) -> dict[str, Any]:
        setup = session.settings.setup
        cells = setup.cell_zone_conditions.get_state()
        faces = setup.boundary_conditions.get_state()
        if not isinstance(cells, dict) or not isinstance(faces, dict):
            raise ValueError("Zone topology unavailable")
        regions = sorted(name for group in cells.values() for name in group)
        boundaries = {name: kind.replace("_", "-") for kind, group in faces.items()
                      if kind != "interior" and hasattr(getattr(setup.boundary_conditions, kind), 'get_object_names')
                      for name in group}
        return {"cell_zones": regions, "boundary_zones": boundaries}

    def source_checkpoint(self, label: str) -> str:
        # An empty owned solver has no case-data pair to save. Never infer emptiness from a read error.
        session = self._require_session()
        valid = session.scheme.eval('(case-valid?)')
        if valid is True:
            return self.checkpoint(label)
        if valid is not False or self._shadow_state or session.settings.file.read_data.is_active():
            raise ValueError('Cannot establish empty solver baseline')
        self._empty_checkpoint = f"empty-owned:{label}"
        return self._empty_checkpoint

    def build_mesh(self, plan, root, guard):
        from .meshing import generate
        if self.connected:
            raise ValueError('independent_meshing_session_required')
        return generate(plan, root, guard, self._read_zone_topology)

    def _load(self, plan: CompiledTransactionPlan) -> None:
        session = self._require_session()
        op = plan.ops[0]
        path = Path(op.params['source_path'])
        if self.dimension != op.params['dimension'] or _sha256_file(path) != op.params['sha256']:
            raise ValueError('Source hash or dimension changed before loading')
        state = {'source_path': str(path), 'source_kind': op.op_type.removeprefix('load_')}
        if op.op_type == 'load_mesh':
            session.settings.file.read_mesh(file_name=str(path))
        elif op.op_type == 'load_case':
            session.settings.file.read_case(file_name=str(path))
        else:
            data = path.with_name(path.name[:-7] + '.dat.h5')
            if _sha256_file(data) != op.params['data_sha256']:
                raise ValueError('Data hash changed before restart')
            validate_pair(path, data, {**plan.spec_ir.extras, 'fluid': plan.spec_ir.extras['material_spec']})
            session.settings.file.read_case_data(file_name=str(path))
            if not session.application_runtime.is_solution_data_available():
                raise ValueError('Missing restart solution')
            state['data_path'] = str(data)
        self._shadow_state = state
        from .meshing import checked_mesh_import
        # Fluent's transcript callback can outlive transcript.stop() briefly. Keep the
        # file in the owned session directory; deleting a TemporaryDirectory here can
        # race that callback on Windows and roll back an otherwise valid mesh load.
        with tempfile.NamedTemporaryFile(dir=self._ensure_work_dir(), prefix='native-check-',
                                         suffix='.trn', delete=False) as stream:
            check_path = Path(stream.name)
        self._receipt['native_check'], conversion = checked_mesh_import(
            session, self.dimension, op.params.get('scale_factor'), check_path)
        if conversion is not None:
            self._receipt['native_check']['coordinate_scale'] = conversion
        self._receipt['native_check']['transcript'] = check_path.read_bytes().decode('ascii', errors='replace')
        if plan.spec_ir.extras.get('schema_version') != 3:
            pre_convert = op.params.get('pre_convert_zones') or {}
            for key, actual in self._read_zone_topology(session).items():
                expected_val = (
                    {**plan.expected_readback[key], **pre_convert}
                    if key == 'boundary_zones' and pre_convert
                    else plan.expected_readback[key]
                )
                if actual != expected_val:
                    raise ValueError(f'Loaded {key} does not match frozen bindings: {actual}')

    def solve_plan(self, plan: CompiledTransactionPlan, authorize_step: Callable[[], None]) -> None:
        from omp_platform.tx.vof import is_initialization
        from omp_platform.tx.vof_probe import is_probe
        initial = is_initialization(plan)
        probe = is_probe(plan)
        if not (initial or probe):
            _require_live_physics(plan)
        elif (self._empty_checkpoint != f'empty-owned:{authorize_step.tx_id}'
              or self._explicit_work_dir != authorize_step.store.run_dir.resolve()
              or authorize_step.worker or not {'solve', 'qualify'} <= set(authorize_step.grant['allow_actions'])):
            raise BackendUnavailableError('vof_empty_session_required', 'Use a fresh authorized initialization session')
        session = self._require_session()
        matrix = plan.context['capabilities']
        if (session.get_fluent_version().value != matrix['product_version']
                or str(session.application_runtime.get_build_info().build_id) != matrix['build_id']
                or not session.health_check.is_serving):
            raise ValueError('Fluent build or health differs from the bound host')
        if self._explicit_work_dir is None:
            raise ValueError('A bound run directory is required')
        if probe:
            from .vof_probe import run_probe
            self._receipt = {}
            authorize_step()
            self._receipt['vof_probe'] = run_probe(session, plan, authorize_step)
            return
        if initial:
            from .vof_initial import initialize_case
            self._receipt = {}
            authorize_step()
            self._load(plan)
            self._receipt['regional'] = initialize_case(session, plan, self._explicit_work_dir, authorize_step,
                                                        self._receipt['native_check'])
            return
        if plan.spec_ir.extras.get('execution') == 'regional_setup':
            from .regional import setup_case
            self._receipt = {}
            authorize_step()
            self._load(plan)
            self._receipt['regional'] = setup_case(session, plan, self._explicit_work_dir, authorize_step, self._receipt['native_check'])
            return
        final = self._explicit_work_dir / 'solve' / 'final'
        if final.exists() and any(final.iterdir()):
            raise ValueError('Final directory is not empty; create a new run')
        stages = []
        self._receipt = {}
        journal = authorize_step.journal
        resume = journal.resume if journal else None
        if resume:
            authorize_step()
            if 'udf' in plan.spec_ir.extras:
                from omp_platform.tx.udf import verify_library
                verify_library(self._explicit_work_dir, plan.spec_ir.extras, resume['methods']['udf_build'])
            if not self.rollback(resume['resume_ref']).get('verified'):
                raise ValueError('resume_checkpoint_failed')
            settings = plan.ops[1].params
            methods, stages = resume['methods'], resume['stages']
            if 'regional' in settings:
                from .regional import runtime_settings
                settings = runtime_settings(settings, methods['regional_topology'], methods['interface_walls'])
                if settings['regional']['continuity_signs'] != methods.get('continuity_signs', {}):
                    raise ValueError('regional_resume_continuity_sign_mismatch')
            if not methods.get('settings_audit'):
                raise ValueError('missing_resume_settings_baseline')
            verify_settings(session, settings, methods, 'restore')
            if len(stages) != resume['stage']:
                raise ValueError('resume_stage_mismatch')
            journal.commit(dict(resume, batches=[]), restartable=True)
        for op in plan.ops:
            authorize_step()
            if resume and op.order < 30 + resume['stage']:
                continue
            if op.op_type.startswith('load_'):
                self._load(plan)
            elif op.op_type == 'regional_setup':
                from .regional import runtime_settings, setup_case
                regional = setup_case(session, plan, self._explicit_work_dir, authorize_step, self._receipt['native_check'])
                settings = runtime_settings(op.params, regional['regional_topology'], regional['interface_walls'])
            elif op.op_type in {'configure_flow', 'verify_setup'}:
                settings = copy.deepcopy(op.params)
                if op.op_type == 'verify_setup' and settings.get('allowed_transitions'):
                    restart_transitions = apply_restart_transitions(session, settings)
                    self._receipt['restart_transitions'] = restart_transitions
                if 'prior_conditions' in settings:
                    configure_flow(session, dict(settings, conditions=settings['prior_conditions']), write=False)
                    authorize_step()
                configure_flow(session, settings, write=op.op_type == 'configure_flow' or 'prior_conditions' in settings)
            elif op.op_type == 'verify_species':
                from .steady import _mixture_species_names
                mix = session.settings.setup.materials.mixture[settings['material']['name']]
                if _mixture_species_names(mix) != op.params['species']:
                    raise ValueError('Unexpected live mixture species order')
            elif op.op_type == 'setup_numerics':
                methods = numerics(session, op.params)
                methods['native_check'] = self._receipt['native_check']
                if self._receipt.get('restart_transitions'):
                    methods['restart_transitions'] = list(self._receipt['restart_transitions'])
                if 'regional' in settings:
                    methods.update(regional)
                verify_settings(session, settings, methods, 'post_model_setup')
            elif op.op_type == 'initialize':
                self.initialize(op.params['method'])
                if not session.application_runtime.is_solution_data_available():
                    raise ValueError('Initialization produced no solution')
            elif op.op_type == 'set_relaxation':
                name, value = op.params['name'], op.params['value']
                before = self.readback([name])[name]
                if before == value:
                    raise ValueError('No change; cannot qualify an unexercised control')
                ref = self.checkpoint(f'{authorize_step.tx_id}-initial-relaxation')
                authorize_step()
                self._set_relaxation(name, value)
                methods['adjustment'] = {'checkpoint':ref, 'name':name, 'before':before, 'observed':self.readback([name])[name]}
            elif op.op_type == 'solve_stage':
                history = self._explicit_work_dir / 'solve' / f'stage-{len(stages)}.trn'
                if journal and not journal.tx_id:
                    journal.begin({'configure_stage':len(stages)})
                if (not journal and stages and op.params.get('time_mode') == 'transient'
                        and settings['physics']['time_mode'] == 'steady'):
                    stages[-1]['handoff_checkpoint'] = self.checkpoint(f'{authorize_step.tx_id}-steady-handoff')
                    authorize_step()
                apply_stage(session, op.params, settings=settings, methods=methods)
                last_stage = len(stages)+1 == plan.expected_readback['stages_verified']
                verify_settings(session, settings, methods, f'stage_{len(stages)}_start', params=op.params, final=last_stage)
                is_transient_stage = op.params.get('time_step_s') is not None and op.params.get('num_time_steps') is not None
                if is_transient_stage:
                    stages.append(
                        run_transient_stage(
                            self,
                            session,
                            op.params,
                            settings,
                            len(stages),
                            authorize_step,
                            methods,
                            stages,
                            run_dir=self._explicit_work_dir,
                            final=last_stage,
                        )
                    )
                elif op.params.get('monitor'):
                    if journal and journal.tx_id:
                        journal.commit(dict(stage=len(stages), methods=methods, stages=stages, batches=[], last_iteration=None))
                    stages.append(monitored_stage(self, session, op.params, settings, len(stages), authorize_step, methods, stages))
                    if stages[-1]['stop'] != 'converged' and len(stages) < plan.expected_readback['stages_verified']:
                        raise ValueError('Stage budget exhausted before switch')
                else:
                    stages.append(run_stage(session, op.params, history))
                    verify_settings(session, settings, methods, f'stage_{len(stages)-1}_end', final=last_stage)
            elif op.op_type == 'save_verify':
                if journal:
                    journal.begin('save_verify', final=True)
                case, data = self.save_case_data(final)
                if 'regional' in settings:
                    from .regional import _topology
                    topology, _, face_spans = _topology(case, plan.spec_ir.extras['source'], settings)
                    if topology != methods['regional_topology']:
                        raise ValueError('regional_final_topology_changed')
                    pair = validate_pair(case, data, plan.spec_ir.extras)
                else:
                    pair = validate_pair(case, data, {**plan.spec_ir.extras, 'fluid': settings['material']})
                authorize_step()
                conversion = methods['native_check'].get('coordinate_scale')
                volume = any(m['kind'] == 'volume' for m in (settings.get('measurements') or {}).values())
                if 'udf' in settings:
                    from .regional_udf import fresh_session
                    session = fresh_session(self, plan, methods, authorize_step)
                elif conversion or volume:
                    from .regional_udf import restart_solver
                    session = restart_solver(self, plan, authorize_step)
                session.settings.file.read_case_data(file_name=str(case))
                if not session.application_runtime.is_solution_data_available():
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
                authorize_step()
                actual = methods['settings_audit'][-1]['controls']['discretization']
                if any(actual.get(k)!=v for k,v in plan.ops[-2].params['discretization'].items()):
                    raise ValueError('final_discretization_mismatch')
                methods['discretization'] = actual
                if 'turbulent_schmidt' in settings['physics']:
                    methods['reloaded_sct'] = session.rp_vars('species/sct')
                if settings['physics'].get('enhanced_wall'):
                    methods['reloaded_wall'] = session.settings.setup.models.viscous.near_wall_treatment.wall_treatment.get_state()
                if 'adjustment' in methods:
                    key = methods['adjustment']['name']
                    methods['adjustment']['reloaded'] = self.readback([key])[key]
                    if not any(s.get('monitor', {}).get('recovery') for s in plan.spec_ir.extras['solution']['stages']):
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
                fluxes = surface_fluxes(session, settings)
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
                if stages[-1].get('batches') and stages[-1].get('mode') != 'transient' and plan.ops[-2].params.get('monitor'):
                    from omp_platform.jobs.convergence import Convergence
                    policy = plan.ops[-2].params['monitor']
                    terminal = stages[-1]['last']
                    final_check = Convergence.for_settings(policy, settings).sample(
                        terminal['values'], fluxes, 0., iteration=terminal['iter'])
                    stages[-1]['reload_metrics'] = final_check['metrics']
                    if not final_check['balanced'] and stages[-1]['stop'] == 'converged':
                        raise ValueError('Post-reload conservation mismatch')
                    for name, value in final_check['observables'].items():
                        before = stages[-1]['batches'][-1]['observables'][name]
                        obs = policy['observables'][name]
                        if abs(value - before) > obs['absolute_tol'] + obs['relative_tol'] * abs(before):
                            raise ValueError('Post-reload observable mismatch: ' + name)
                self._receipt = {'schema_version': 3 if 'regional' in settings else 2, 'reloaded': True, 'finite_ok': True,
                                 'setup_verified': True, 'stages_verified': len(stages), 'final_verified': True,
                                 'pair': pair, 'stages': stages, 'fluxes': fluxes, 'methods': methods,
                                 'cas_sha256': _sha256_file(case), 'dat_sha256': _sha256_file(data)}
                if stages[-1].get('transient_storage'):
                    self._receipt['transient_storage'] = stages[-1]['transient_storage']
                (final / 'reload-receipt.json').write_text(json.dumps(self._receipt, allow_nan=False, indent=2), encoding='utf-8')
            else:
                raise ValueError(f'Unknown execution operation: {op.op_type}')

    def _set_relaxation(self, name, value):
        group = self._require_session().settings.solution.controls.under_relaxation
        expected = dict(group.get_state())
        expected[_RELAXATION_KEYS[name]] = value
        group.set_state({_RELAXATION_KEYS[name]: value})
        if group.get_state() != expected:
            raise ValueError('Relaxation readback mismatch')

    def apply_plan(self, plan: CompiledTransactionPlan) -> None:
        _require_live_physics(plan)
        session = self._require_session()
        for op in plan.ops:
            if op.op_type in {'load_mesh', 'load_case', 'load_case_data'}:
                self._load(plan)
                return
            elif op.op_type == "set_relaxation":
                self._set_relaxation(op.params['name'], op.params['value'])
                return
            elif op.op_type == "setup_energy":
                session.settings.setup.models.energy.enabled.set_state(bool(op.params["enabled"]))
            elif op.op_type == "setup_turbulence":
                tm = str(op.params["model"])
                visc = session.settings.setup.models.viscous
                if tm == "laminar":
                    visc.model.set_state("laminar")
                elif tm == "k-epsilon-realizable":
                    visc.model.set_state("k-epsilon")
                    visc.k_epsilon_model.set_state("realizable")
                else:
                    visc.model.set_state("k-omega")
                    visc.k_omega_model.set_state("sst")
            elif op.op_type == "set_velocity_inlet" and op.boundary is not None:
                bc = session.settings.setup.boundary_conditions.velocity_inlet[op.boundary]
                inlet_mode(bc.momentum, 'velocity-inlet', op.boundary, write=False)
                self._get_bc_param(bc, ("momentum", "velocity", "value")).set_state(float(op.params["velocity_m_s"]))
            elif op.op_type == "set_mass_flow_inlet" and op.boundary is not None:
                bc = session.settings.setup.boundary_conditions.mass_flow_inlet[op.boundary]
                inlet_mode(bc.momentum, 'mass-flow-inlet', op.boundary, write=False)
                self._get_bc_param(bc, ("momentum", "mass_flow_rate", "value")).set_state(
                    float(op.params["mass_flow_kg_s"])
                )
            elif op.op_type == "set_wall_heat_flux" and op.boundary is not None:
                bc = session.settings.setup.boundary_conditions.wall[op.boundary]
                self._get_bc_param(bc, ("thermal", "heat_flux", "value")).set_state(float(op.params["heat_flux_w_m2"]))
            elif op.op_type == "run_iterations":
                session.settings.solution.run_calculation.iterate(iter_count=int(op.params["iterations"]))

            else:
                raise ValueError(f"Unsupported operation: {op.op_type}")

        self._shadow_state.update(plan.normalized_patch)
        for op in plan.ops:
            if op.op_type == "set_wall_heat_flux":
                self._shadow_state["thermal_boundary"] = op.boundary

    def switch_to_solver(self) -> dict[str, Any]:
        session = self._require_session()
        if hasattr(session, "switch_to_solver") and callable(session.switch_to_solver):
            new_session = session.switch_to_solver()
            if new_session is not None:
                self._session = new_session
            return {"mode": "solver", "switched": True}
        return {"mode": "solver", "switched": False, "note": "already_in_solver_mode"}

    def initialize(self, method: str = "hybrid") -> dict[str, Any]:
        session = self._require_session()
        init_obj = session.settings.solution.initialization
        m = str(method).strip().lower()
        if m == "hybrid":
            init_obj.hybrid_initialize()
        elif m == "standard":
            init_obj.standard_initialize()
        elif m == "fmg":
            init_obj.hybrid_initialize()
            fmg_node = getattr(init_obj, "fmg", None)
            if fmg_node is not None and hasattr(fmg_node, "fmg_initialize"):
                fmg_node.fmg_initialize()
            else:
                init_obj.fmg_initialize()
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
        import json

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

    def rollback(self, checkpoint_ref: str) -> dict[str, Any]:
        session = self._require_session()
        if self._empty_checkpoint and checkpoint_ref == self._empty_checkpoint:
            # exit() alone may return while the solver is still running.
            result = self.disconnect()
            verified = result["exited"] and session.wait_process_finished(wait=15) is True
            return {"verified": verified, "checkpoint_ref": checkpoint_ref}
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
        try:
            session.settings.file.read_case_data(file_name=str(cas))
        except Exception as exc:  # noqa: BLE001
            return {"verified": False, "error": f"read_case_data failed: {exc}"}
        if not session.application_runtime.is_solution_data_available():
            return {'verified': False, 'error': 'missing_solution_after_restore'}
        self._shadow_state = copy.deepcopy(saved_state)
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

    def reload_case_data(self, cas_path: Path, dat_path: Path) -> dict[str, Any]:
        session = self._require_session()
        try:
            evidence = validate_pair(cas_path, dat_path)
        except (OSError, KeyError, ValueError, IndexError) as exc:
            return {'reloaded': False, 'finite_ok': False, 'error': str(exc)}
        session.settings.file.read_case_data(file_name=str(cas_path))
        valid = session.application_runtime.is_solution_data_available() is True
        return {'reloaded': valid, 'finite_ok': valid, 'finite_check': 'hdf5_verified', 'pair': evidence}
