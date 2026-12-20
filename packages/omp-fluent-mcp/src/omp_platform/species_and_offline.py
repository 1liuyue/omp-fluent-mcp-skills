"""Reusable PyFluent 24.2 Species Transport, strict interpolation, HDF5 SV_Y, and FlexNet helpers.

Encapsulates verified workarounds and anti-regression guards discovered during multi-case
tracer-dilution CFD studies on Ansys Fluent 2024 R2 (v242-sp0):
- Two-species non-reacting mixture setup via TUI change-create (avoids Scheme CAR error)
- Dictionary-based discretization_scheme.set_state() (avoids AttributeError on 'pressure')
- Strict cross-mesh interpolation read with explicit 'ok' confirmation (no silent cold fallback)
- Direct HDF5 reader for 2D SV_Y species mass-fraction arrays (bypasses vtkFLUENTCFFReader scramble)
- Meshed-area tracer dilution flow rate & relative error computation
- Lightweight local FlexNet ansyslmd preflight check before batch launches
"""
from __future__ import annotations

import math
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import numpy as np


def configure_two_species_mixture(
    session: Any,
    *,
    tracer_name: str,
    tracer_rho: float,
    tracer_mu: float,
    tracer_mw: float,
    diffusivity_m2_s: float,
    bulk_name: str = "smoke",
    bulk_rho: float = 1.16,
    bulk_mu: float = 1.72e-5,
    bulk_mw: float = 29.0,
    mixture_name: str = "mixture-template",
) -> dict[str, Any]:
    """Configure a non-reacting two-species incompressible mixture on Fluent 24.2.

    Lists the tracer species first (index 0) and the bulk carrier species last (computed
    as 1 - Y_0 by Fluent). Uses TUI ``define/materials/change-create`` to avoid the v242
    Scheme ``CAR: invalid argument [1]: wrong type [not a pair]`` error when assigning
    ``mixture.species.volumetric_species`` directly.
    """
    if tracer_name == bulk_name:
        raise ValueError("tracer_name and bulk_name must be distinct")

    sp_mod = session.settings.setup.models.species
    sp_mod.model.option.set_state("species-transport")
    try:
        sp_mod.reactions.enable_volumetric_reactions.set_state(False)
    except Exception:
        pass

    fluid_coll = session.settings.setup.materials.fluid
    existing = list(fluid_coll.get_object_names())
    base = "air" if "air" in existing else existing[0]

    for mat_name, rho, mu, mw in (
        (bulk_name, bulk_rho, bulk_mu, bulk_mw),
        (tracer_name, tracer_rho, tracer_mu, tracer_mw),
    ):
        if mat_name not in list(fluid_coll.get_object_names()):
            fluid_coll.make_a_copy(from_=base, to=mat_name)
        mat = fluid_coll[mat_name]
        mat.density.option.set_state("constant")
        mat.density.value.set_state(float(rho))
        mat.viscosity.option.set_state("constant")
        mat.viscosity.value.set_state(float(mu))
        mat.molecular_weight.value.set_state(float(mw))

    mix_coll = session.settings.setup.materials.mixture
    mix_names = list(mix_coll.get_object_names())
    target_mix = mixture_name if mixture_name in mix_names else mix_names[0]
    session.tui.define.materials.change_create(
        target_mix,
        target_mix,
        "yes",
        "2",
        tracer_name,
        bulk_name,
        "0",
        "0",
        "no",
        "no",
        "no",
        "no",
        "no",
        "no",
    )

    mix = mix_coll[target_mix]
    mix.density.option.set_state("volume-weighted-mixing-law")
    mix.viscosity.option.set_state("mass-weighted-mixing-law")
    mix.mass_diffusivity.option.set_state("constant-dilute-appx")
    mix.mass_diffusivity.value.set_state(float(diffusivity_m2_s))

    # Fluent auto-enables energy when switching to species-transport (default ideal-gas density);
    # disable it after switching to volume-weighted-mixing-law for isothermal incompressible flows.
    session.settings.setup.models.energy.enabled.set_state(False)

    cz_names = list(session.settings.setup.cell_zone_conditions.fluid.get_object_names())
    for cz in cz_names:
        session.settings.setup.cell_zone_conditions.fluid[cz].general.material.set_state(target_mix)

    return {
        "mixture": target_mix,
        "species_order": [tracer_name, bulk_name],
        "density_law": "volume-weighted-mixing-law",
        "viscosity_law": "mass-weighted-mixing-law",
        "diffusivity_m2_s": float(diffusivity_m2_s),
        "energy_enabled": False,
        "cell_zones": cz_names,
    }


def set_discretization_schemes(
    session: Any,
    *,
    second_order: bool = True,
    pressure: str = "second-order",
) -> dict[str, str]:
    """Set discretization schemes via dict ``set_state()`` (avoids v242 AttributeError)."""
    disc = session.settings.solution.methods.discretization_scheme
    scheme = "second-order-upwind" if second_order else "first-order-upwind"
    current = dict(disc())
    updated = {k: (pressure if k == "pressure" else scheme) for k in current}
    disc.set_state(updated)
    return updated


def read_interpolation_strict(session: Any, ip_path: str | Path) -> str:
    """Read a Fluent interpolation (.ip) file with explicit 'ok' overwrite confirmation.

    Raises FileNotFoundError or RuntimeError rather than silently falling back to a cold solve.
    """
    path = Path(ip_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Interpolation file not found: {path}")
    try:
        session.tui.file.interpolate.read_data("ok", str(path))
    except Exception as exc:
        raise RuntimeError(f"Failed to read Fluent interpolation file {path}: {exc}") from exc
    return str(path)


def read_h5_species_mass_fraction(
    dat_path: str | Path,
    *,
    species_index: int = 0,
    phase: str = "phase-1",
    zone_dataset: str = "1",
) -> np.ndarray:
    """Read exact cell-centered species mass fraction directly from Fluent ``.dat.h5``.

    Bypasses the ``vtkFLUENTCFFReader`` memory-layout scramble on 2D ``(N, n_species)``
    ``SV_Y`` arrays by reading ``results/1/{phase}/cells/SV_Y/{zone_dataset}`` with ``h5py``.
    """
    import h5py

    path = Path(dat_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Fluent data file not found: {path}")
    ds_path = f"results/1/{phase}/cells/SV_Y/{zone_dataset}"
    with h5py.File(path, "r") as hf:
        if ds_path not in hf:
            raise KeyError(f"Dataset '{ds_path}' not found in {path}")
        raw = np.asarray(hf[ds_path][:], dtype=np.float64)
    if raw.ndim == 1:
        if species_index != 0:
            raise IndexError(f"1D SV_Y array has no species_index={species_index}")
        return raw
    if raw.ndim == 2:
        if not (0 <= species_index < raw.shape[1]):
            raise IndexError(f"species_index={species_index} out of range for shape {raw.shape}")
        return np.ascontiguousarray(raw[:, species_index], dtype=np.float64)
    raise ValueError(f"Unexpected SV_Y array rank {raw.ndim} with shape {raw.shape}")


def mass_to_volume_fraction(
    y_tracer: np.ndarray,
    *,
    rho_tracer: float,
    rho_bulk: float,
) -> np.ndarray:
    """Convert incompressible tracer mass fraction Y_T to volume fraction X_T."""
    if rho_tracer <= 0.0 or rho_bulk <= 0.0:
        raise ValueError("Densities must be positive")
    y = np.clip(np.asarray(y_tracer, dtype=np.float64), 0.0, 1.0)
    num = y / float(rho_tracer)
    den = num + (1.0 - y) / float(rho_bulk)
    return num / np.maximum(den, 1e-30)


def compute_tracer_dilution_error(
    *,
    v_tracer_m_s: float,
    tracer_mesh_area_m2: float,
    q_true_m3_s: float,
    x_sampled_vol_frac: float,
    x_upstream_vol_frac: float = 0.0,
    x_injected_vol_frac: float = 1.0,
) -> dict[str, float]:
    """Compute dilution-method flow rate (Eq. 5-1) and relative error using meshed nozzle area.

    Using the actual discretized mesh face area ``tracer_mesh_area_m2`` (rather than an
    analytic circle area) eliminates polygon-discretization bias on small internal nozzles.
    """
    if tracer_mesh_area_m2 <= 0.0 or q_true_m3_s <= 0.0:
        raise ValueError("tracer_mesh_area_m2 and q_true_m3_s must be positive")
    denom = float(x_sampled_vol_frac) - float(x_upstream_vol_frac)
    if denom <= 0.0:
        return {
            "v_t1_actual_m3_s": float(v_tracer_m_s) * float(tracer_mesh_area_m2),
            "q_meas_m3_s": math.nan,
            "rel_err_pct": math.nan,
        }
    v_t1 = float(v_tracer_m_s) * float(tracer_mesh_area_m2)
    q_meas = v_t1 * (float(x_injected_vol_frac) - float(x_sampled_vol_frac)) / denom
    rel_err_pct = 100.0 * (q_meas - float(q_true_m3_s)) / float(q_true_m3_s)
    return {
        "v_t1_actual_m3_s": v_t1,
        "q_meas_m3_s": q_meas,
        "rel_err_pct": rel_err_pct,
    }


def check_local_flexnet_daemon(
    *,
    port: str | None = None,
    lmutil_path: str | Path | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Lightweight preflight check confirming local FlexNet ``ansyslmd: UP`` before batch runs."""
    endpoint = (port or os.environ.get("ANSYSLMD_LICENSE_FILE") or "").strip()
    if not endpoint:
        return {"status": "unknown", "daemon_up": False, "reason": "license_endpoint_unset"}
    exe: Path | None = Path(lmutil_path) if lmutil_path is not None else None
    if exe is None:
        roots: list[Path] = []
        try:
            from omp_fluent_mcp.config import detect_ansys_install_parent

            detected_parent = detect_ansys_install_parent()
            if detected_parent is not None:
                roots.append(detected_parent)
        except Exception:
            pass
        awp = os.environ.get("AWP_ROOT242") or os.environ.get("AWP_ROOT241")
        if awp:
            p = Path(awp.strip().strip('"'))
            roots.append(p.parent if re.fullmatch(r"v\d{3}", p.name, re.IGNORECASE) else p)
        for r in roots:
            cand = r / "Shared Files" / "fnp" / "winx64" / "lmutil.exe"
            if cand.is_file():
                exe = cand
                break
    if exe is None or not exe.is_file():
        return {"status": "unknown", "daemon_up": False, "reason": "lmutil_not_found"}

    try:
        proc = subprocess.run(
            [str(exe), "lmstat", "-a", "-c", endpoint],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        lmgrd_up = bool(re.search(r"license server UP", out))
        daemon_up = bool(re.search(r"ansyslmd:\s*UP", out))
        return {
            "status": "ok" if (lmgrd_up and daemon_up) else "daemon_down",
            "lmgrd_up": lmgrd_up,
            "daemon_up": daemon_up,
            "port": endpoint,
            "lmutil": str(exe),
            "returncode": proc.returncode,
        }
    except Exception as exc:
        return {"status": "error", "daemon_up": False, "reason": f"{type(exc).__name__}: {exc}"}
