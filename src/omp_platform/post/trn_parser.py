"""Zero-license Fluent transcript (.trn) parser for residuals, mass flux balance, pathology, and divergence flags."""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Callable

_HEADER_RE = re.compile(r"^\s*iter\s+(.+?)\s+time/iter\s*$")
_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_NON_FINITE_RE = re.compile(
    r"^[+-]?(?:nan(?:\([^)]*\))?|inf(?:inity)?|1\.#(?:qnan|snan|ind|inf)0*)$",
    re.IGNORECASE,
)
_MASS_HEADER_RE = re.compile(r"Mass Flow Rate(?:\s*\[([^\]]+)\])?", re.IGNORECASE)
_MASS_ROW_RE = re.compile(r"^\s*([A-Za-z0-9_.:/-]+)\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
_COUPLED_FLOW_COLS = frozenset({"continuity", "x-velocity", "y-velocity", "z-velocity", "velocity"})
_MAX_NON_FINITE_FLAGS = 10

_PATHOLOGY_PATTERNS: tuple[tuple[str, str], ...] = (
    ("reversed_flow", "reversed flow"),
    ("turbulent_viscosity_limited", "turbulent viscosity limited"),
    ("temperature_limited", "temperature limited"),
    ("pressure_limited", "pressure limited"),
)

_FATAL_PATTERNS: tuple[tuple[str, str], ...] = (
    ("floating_point_exception", "floating point exception"),
    ("divergence_detected", "divergence detected"),
    ("amg_divergence", "amg solver: divergence"),
    ("negative_cell_volume", "negative cell volume"),
    ("cortex_fatal_signal", "cortex received a fatal signal"),
    ("mpi_host_node_error", "error: host_to_node"),
    ("license_lost", "flexnet licensing error"),
    ("license_lost", "license checkout failed"),
)


def _decode_trn_line(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gb18030", errors="replace")


def parse_fluent_trn(trn_path: str | Path, *, on_residual: Callable[[dict], None] | None = None) -> dict[str, Any]:
    """Parse a Fluent `.trn` transcript into structured residual, mass flux, pathology, and divergence evidence.

    Distinguishes coupled multi-equation residual rows (including 3-column 2D laminar
    ``continuity x-velocity y-velocity`` as well as 3D/turbulent/thermal sets)
    from frozen-flow single/dual-equation rows (e.g. species-only polish).
    Streams the transcript line-by-line and flags any non-finite (NaN/Inf) residual row.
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
    fatal_signals: dict[str, int] = {}
    non_finite_flag_count = 0
    non_finite_row_count = 0
    pathology_counts: dict[str, int] = {}
    pathology_samples: dict[str, str] = {}
    residual_row_count = 0

    with path.open("rb") as fh:
        for raw_bytes in fh:
            line = _decode_trn_line(raw_bytes).rstrip("\r\n")
            low = line.lower()
            matched_fatal = False
            for f_key, f_needle in _FATAL_PATTERNS:
                if f_needle in low:
                    fatal_signals[f_key] = fatal_signals.get(f_key, 0) + 1
                    matched_fatal = True
            if matched_fatal:
                divergence_flags.append(line.strip()[:120])

            for p_key, p_needle in _PATHOLOGY_PATTERNS:
                if p_needle in low:
                    pathology_counts[p_key] = pathology_counts.get(p_key, 0) + 1
                    pathology_samples.setdefault(p_key, line.strip()[:120])

            mh = _HEADER_RE.match(line)
            if mh:
                current_cols = mh.group(1).split()
                continue

            # Parse iteration residual lines (explicitly detect NaN/Inf rows instead of silently skipping)
            if current_cols:
                toks = line.strip().split()
                if len(toks) >= len(current_cols) + 1 and toks[0].isdigit():
                    row_tokens = toks[1 : 1 + len(current_cols)]
                    if all(_NUM_RE.match(t) or _NON_FINITE_RE.match(t) for t in row_tokens):
                        iter_no = int(toks[0])
                        vals: dict[str, float] = {}
                        non_finite_col: tuple[str, str] | None = None
                        for col, raw_v in zip(current_cols, row_tokens):
                            if _NON_FINITE_RE.match(raw_v):
                                non_finite_col = (col, raw_v)
                                break
                            v = float(raw_v)
                            if not math.isfinite(v):
                                non_finite_col = (col, raw_v)
                                break
                            vals[col] = v
                        if non_finite_col is not None:
                            non_finite_row_count += 1
                            if non_finite_flag_count < _MAX_NON_FINITE_FLAGS:
                                divergence_flags.append(
                                    f"non_finite_residual_row:iter={iter_no}:{non_finite_col[0]}={non_finite_col[1]}"
                                )
                                non_finite_flag_count += 1
                        else:
                            residual_row_count += 1
                            record = {"iter": iter_no, "columns": list(current_cols), "values": vals}
                            if on_residual:
                                on_residual(record)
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
        "fatal_signals": fatal_signals,
        "non_finite_row_count": non_finite_row_count,
        "pathology_warnings": pathology_warnings,
    }
