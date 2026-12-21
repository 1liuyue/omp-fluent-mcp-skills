"""Lazy-loaded, session-isolated live PyFluent backend for Ansys Fluent 24.2 SP0."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import tempfile
from pathlib import Path
from typing import Any, Callable


class BackendUnavailableError(RuntimeError):
    """Raised when live PyFluent backend is requested without ansys-fluent-core installed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


_SUPPORTED_PATCH_KEYS = frozenset(
    {
        "iterations",
        "turbulence_model",
        "energy_enabled",
        "boundary",
        "thermal_boundary",
        "velocity_m_s",
        "mass_flow_kg_s",
        "heat_flux_w_m2",
    }
)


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

    def connect(self) -> dict[str, Any]:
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

    def apply_patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        self._raise()
        return {}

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
    - `apply_patch()` is fail-closed on unsupported keys (raises ValueError).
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

    def connect(self) -> dict[str, Any]:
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
        self._session = launch_fn(
            dimension=self.dimension,
            precision=self.precision,
            processor_count=self.processor_count,
            mode="solver",
            ui_mode="no_gui",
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
                    val = self._get_bc_param(bc, ("momentum", "velocity", "value")).get_state()
                    result[k] = float(val)
                except Exception:  # noqa: BLE001
                    result[k] = None
            elif k == "mass_flow_kg_s" and boundary:
                try:
                    bc = session.settings.setup.boundary_conditions.mass_flow_inlet[boundary]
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

    def apply_patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        import math

        session = self._require_session()
        unsupported = sorted(set(patch.keys()) - _SUPPORTED_PATCH_KEYS)
        if unsupported:
            raise ValueError(f"unsupported_patch_keys: {unsupported}")

        # Validate ALL fields before issuing any mutating call to Fluent.
        validated_iters: int | None = None
        if "iterations" in patch:
            if isinstance(patch["iterations"], bool):
                raise ValueError("iterations must be an integer >= 0")
            validated_iters = int(patch["iterations"])
            if validated_iters < 0:
                raise ValueError("iterations must be >= 0")

        validated_tm: str | None = None
        if "turbulence_model" in patch:
            validated_tm = str(patch["turbulence_model"]).strip().lower()
            if validated_tm not in {"laminar", "sst-k-omega", "k-omega-sst", "k-epsilon-realizable"}:
                raise ValueError(f"Unsupported turbulence_model: {validated_tm!r}")

        validated_energy: bool | None = None
        if "energy_enabled" in patch:
            if not isinstance(patch["energy_enabled"], bool):
                raise ValueError("energy_enabled must be a boolean")
            validated_energy = patch["energy_enabled"]

        boundary = str(patch["boundary"]).strip() if patch.get("boundary") is not None else None
        thermal_boundary = (
            str(patch["thermal_boundary"]).strip()
            if patch.get("thermal_boundary") is not None
            else boundary
        )

        validated_vel: float | None = None
        if "velocity_m_s" in patch:
            if not boundary:
                raise ValueError("velocity_m_s requires a non-empty 'boundary' name")
            if isinstance(patch["velocity_m_s"], bool) or not math.isfinite(float(patch["velocity_m_s"])):
                raise ValueError("velocity_m_s must be a finite number")
            validated_vel = float(patch["velocity_m_s"])

        validated_mdot: float | None = None
        if "mass_flow_kg_s" in patch:
            if not boundary:
                raise ValueError("mass_flow_kg_s requires a non-empty 'boundary' name")
            if isinstance(patch["mass_flow_kg_s"], bool) or not math.isfinite(float(patch["mass_flow_kg_s"])):
                raise ValueError("mass_flow_kg_s must be a finite number")
            validated_mdot = float(patch["mass_flow_kg_s"])

        validated_qflux: float | None = None
        if "heat_flux_w_m2" in patch:
            if not thermal_boundary:
                raise ValueError("heat_flux_w_m2 requires a non-empty 'thermal_boundary' or 'boundary' name")
            if isinstance(patch["heat_flux_w_m2"], bool) or not math.isfinite(float(patch["heat_flux_w_m2"])):
                raise ValueError("heat_flux_w_m2 must be a finite number")
            validated_qflux = float(patch["heat_flux_w_m2"])

        # Apply setup/model/BC mutations BEFORE running solver iterations.
        if validated_energy is not None:
            session.settings.setup.models.energy.enabled.set_state(validated_energy)
        if validated_tm is not None:
            visc = session.settings.setup.models.viscous
            if validated_tm == "laminar":
                visc.model.set_state("laminar")
            elif validated_tm == "k-epsilon-realizable":
                visc.model.set_state("k-epsilon")
                visc.k_epsilon_model.set_state("realizable")
            else:
                visc.model.set_state("k-omega")
                visc.k_omega_model.set_state("sst")
        if validated_vel is not None and boundary is not None:
            bc = session.settings.setup.boundary_conditions.velocity_inlet[boundary]
            self._get_bc_param(bc, ("momentum", "velocity", "value")).set_state(validated_vel)
        if validated_mdot is not None and boundary is not None:
            bc = session.settings.setup.boundary_conditions.mass_flow_inlet[boundary]
            self._get_bc_param(bc, ("momentum", "mass_flow_rate", "value")).set_state(validated_mdot)
        if validated_qflux is not None and thermal_boundary is not None:
            bc = session.settings.setup.boundary_conditions.wall[thermal_boundary]
            self._get_bc_param(bc, ("thermal", "heat_flux", "value")).set_state(validated_qflux)
        if validated_iters is not None and validated_iters > 0:
            session.settings.solution.run_calculation.iterate(iter_count=validated_iters)
        self._shadow_state.update(copy.deepcopy(patch))
        return copy.deepcopy(self._shadow_state)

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

    @staticmethod
    def _audit_dat_finiteness(dat_path: Path) -> tuple[bool, str, list[str]]:
        """Inspect HDF5 data file floating-point datasets for NaN/Inf values."""
        hdf5_magic = bytes([0x89, 0x48, 0x44, 0x46, 0x0D, 0x0A, 0x1A, 0x0A])
        with dat_path.open("rb") as fh:
            magic = fh.read(8)
        if magic != hdf5_magic:
            return True, "non_hdf5_skipped", []
        import h5py
        import numpy as np

        non_finite: list[str] = []
        with h5py.File(dat_path, "r") as h5f:
            def _visit(name: str, obj: Any) -> None:
                if isinstance(obj, h5py.Dataset) and np.issubdtype(obj.dtype, np.floating):
                    arr = obj[()]
                    if not np.all(np.isfinite(arr)):
                        non_finite.append(name)

            h5f.visititems(_visit)
        if non_finite:
            return False, "hdf5_non_finite_detected", non_finite[:20]
        return True, "hdf5_verified", []

    def reload_case_data(self, cas_path: Path, dat_path: Path) -> dict[str, Any]:
        session = self._require_session()
        if not cas_path.is_file() or not dat_path.is_file():
            return {"reloaded": False, "finite_ok": False, "error": "missing_case_or_data_file"}
        if cas_path.stat().st_size == 0 or dat_path.stat().st_size == 0:
            return {"reloaded": False, "finite_ok": False, "error": "empty_case_or_data_file"}
        session.settings.file.read_case_data(file_name=str(cas_path))
        try:
            finite_ok, finite_check, bad_datasets = self._audit_dat_finiteness(dat_path)
        except Exception as exc:  # noqa: BLE001
            return {
                "reloaded": True,
                "cas_path": str(cas_path),
                "dat_path": str(dat_path),
                "finite_ok": False,
                "finite_check": "audit_error",
                "error": f"{type(exc).__name__}: {exc}",
            }
        out: dict[str, Any] = {
            "reloaded": True,
            "cas_path": str(cas_path),
            "dat_path": str(dat_path),
            "finite_ok": finite_ok,
            "finite_check": finite_check,
        }
        if bad_datasets:
            out["non_finite_datasets"] = bad_datasets
        return out
