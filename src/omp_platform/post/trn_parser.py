"""Zero-license Fluent transcript (.trn) parser for residuals, mass flux balance, pathology, and divergence flags."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_HEADER_RE = re.compile(r"^\s*iter\s+(.+?)\s+time/iter\s*$")
_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_MASS_HEADER_RE = re.compile(r"Mass Flow Rate(?:\s*\[([^\]]+)\])?", re.IGNORECASE)
_MASS_ROW_RE = re.compile(r"^\s*([A-Za-z0-9_.:/-]+)\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
_COUPLED_FLOW_COLS = frozenset({"continuity", "x-velocity", "y-velocity", "z-velocity", "velocity"})

_PATHOLOGY_PATTERNS: tuple[tuple[str, str], ...] = (
    ("reversed_flow", "reversed flow"),
    ("turbulent_viscosity_limited", "turbulent viscosity limited"),
    ("temperature_limited", "temperature limited"),
    ("pressure_limited", "pressure limited"),
)


def parse_fluent_trn(trn_path: str | Path) -> dict[str, Any]:
    """Parse a Fluent `.trn` transcript into structured residual, mass flux, pathology, and divergence evidence.

    Distinguishes coupled multi-equation residual rows (including 3-column 2D laminar
    ``continuity x-velocity y-velocity`` as well as 3D/turbulent/thermal sets)
    from frozen-flow single/dual-equation rows (e.g. species-only polish).
    """
    path = Path(trn_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Transcript file not found: {path}")

    current_cols: list[str] = []
    last_coupled_residuals: dict[str, Any] | None = None
    last_species_residual: dict[str, Any] | None = None
    mass_flux_block: dict[str, float] = {}
    mass_flux_unit: str | None = None
    in_mass_block = False
    current_mass_block: dict[str, float] = {}
    divergence_flags: list[str] = []
    pathology_counts: dict[str, int] = {}
    pathology_samples: dict[str, str] = {}
    residual_row_count = 0

    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        low = line.lower()
        if (
            "floating point exception" in low
            or "divergence detected" in low
            or "amg solver: divergence" in low
        ):
            divergence_flags.append(line.strip()[:120])

        for p_key, p_needle in _PATHOLOGY_PATTERNS:
            if p_needle in low:
                pathology_counts[p_key] = pathology_counts.get(p_key, 0) + 1
                pathology_samples.setdefault(p_key, line.strip()[:120])

        mh = _HEADER_RE.match(line)
        if mh:
            current_cols = mh.group(1).split()
            continue

        # Parse iteration residual lines
        if current_cols:
            toks = line.strip().split()
            if len(toks) >= len(current_cols) + 1 and toks[0].isdigit() and _NUM_RE.match(toks[1]):
                iter_no = int(toks[0])
                vals: dict[str, float] = {}
                ok = True
                for col, raw_v in zip(current_cols, toks[1 : 1 + len(current_cols)]):
                    if not _NUM_RE.match(raw_v):
                        ok = False
                        break
                    vals[col] = float(raw_v)
                if ok:
                    residual_row_count += 1
                    record = {"iter": iter_no, "columns": list(current_cols), "values": vals}
                    col_set = {c.lower() for c in current_cols}
                    is_coupled = len(current_cols) >= 4 or (
                        len(current_cols) >= 3 and bool(col_set & _COUPLED_FLOW_COLS)
                    )
                    if is_coupled:
                        last_coupled_residuals = record
                    else:
                        last_species_residual = record

        # Parse Mass Flow Rate table blocks (supports [kg/s], [g/s], [lbm/s], etc.)
        m_hdr = _MASS_HEADER_RE.search(line)
        if m_hdr and ("[" in line or line.strip().lower().startswith("mass flow rate")):
            in_mass_block = True
            current_mass_block = {}
            mass_flux_unit = m_hdr.group(1).strip() if m_hdr.group(1) else "kg/s"
            continue
        if in_mass_block:
            if line.strip().startswith("----"):
                continue
            mm = _MASS_ROW_RE.match(line)
            if mm:
                name, num_s = mm.group(1), mm.group(2)
                current_mass_block[name] = float(num_s)
                if name == "Net":
                    mass_flux_block = dict(current_mass_block)
                    in_mass_block = False
            elif line.strip() == "":
                if current_mass_block:
                    mass_flux_block = dict(current_mass_block)
                in_mass_block = False

    # Check high continuity residual flag (heuristic warning only, never silently ignored)
    high_continuity = False
    if last_coupled_residuals is not None:
        cont = last_coupled_residuals["values"].get("continuity")
        if cont is not None and cont > 1e-1:
            high_continuity = True
        if cont is not None and cont > 10.0:
            divergence_flags.append(f"extreme_continuity_residual:{cont:.4e}")

    net_mass = mass_flux_block.get("Net") if mass_flux_block else None
    inlet_mass = sum(v for k, v in mass_flux_block.items() if k != "Net" and v > 0.0) if mass_flux_block else 0.0
    rel_mass_imbalance: float | None = (
        abs(net_mass) / inlet_mass if (net_mass is not None and inlet_mass > 0.0) else None
    )
    if divergence_flags:
        cont_diag = {
            "status": "diverged",
            "rel_mass_imbalance": rel_mass_imbalance,
            "note": "Extreme continuity residual or solver divergence flags detected.",
        }
    elif high_continuity:
        if rel_mass_imbalance is not None and rel_mass_imbalance <= 1e-3:
            cont_diag = {
                "status": "likely_warm_start_scaling_artifact",
                "rel_mass_imbalance": rel_mass_imbalance,
                "note": (
                    "Globally scaled continuity residual > 0.1 while boundary net mass imbalance <= 0.1%; "
                    "verify monitor steadiness and local residual contour."
                ),
            }
        else:
            cont_diag = {
                "status": "unconverged_or_unverified_mass_balance",
                "rel_mass_imbalance": rel_mass_imbalance,
                "note": "Continuity residual > 0.1 without confirmed <= 0.1% net mass conservation.",
            }
    else:
        cont_diag = {
            "status": "ok",
            "rel_mass_imbalance": rel_mass_imbalance,
            "note": "No high continuity residual flag detected.",
        }

    pathology_warnings = {
        k: {"count": pathology_counts[k], "sample": pathology_samples[k]}
        for k in sorted(pathology_counts.keys())
    }

    return {
        "path": str(path),
        "residual_row_count": residual_row_count,
        "last_coupled_residuals": last_coupled_residuals,
        "last_species_residual": last_species_residual,
        "mass_flux_kg_s": mass_flux_block if mass_flux_block else None,
        "mass_flux_unit": mass_flux_unit if mass_flux_block else None,
        "net_mass_flux_kg_s": net_mass,
        "high_continuity_residual": high_continuity,
        "continuity_diagnostic": cont_diag,
        "divergence_flags": divergence_flags,
        "pathology_warnings": pathology_warnings,
    }
