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
    ("negative_cell_volume", "negative volume detected"),
    ("cortex_fatal_signal", "cortex received a fatal signal"),
    ("mpi_host_node_error", "error: host_to_node"),
    ("license_lost", "flexnet licensing error"),
    ("license_lost", "license checkout failed"),
    ("license_lost", "license lost"),
    ("license_lost", "license connection lost"),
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


_FLOW_TIME_RE = re.compile(
    r"Flow\s+time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"(?:\s*s)?(?:,\s*time\s+step\s*=\s*(\d+))?",
    re.IGNORECASE,
)
_TIME_STEP_ONLY_RE = re.compile(r"^\s*(?:Updating solution at time level|Time step)\s*[=:]?\s*(\d+)", re.IGNORECASE)
_CONVERGED_ITER_RE = re.compile(r"^\s*!\s*(\d+)\s+solution is converged", re.IGNORECASE)


def parse_transient_trn(
    trn_path: str | Path, *, max_iter_per_step: int | None = None,
    previous_residuals: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dedicated parser for Fluent `dual_time_iterate` transcripts.

    Extracts per-time-step physical flow time (`Flow time = ...`), time-step index,
    inner iteration count, inner-iteration convergence flag, final residuals per step,
    and fatal/divergence/non-finite/pathology signals without assuming steady-state
    monotonic remaining-iteration counters. Supply the preceding batch's verified
    terminal row within a stage to check the first echo and iteration number.
    """
    path = Path(trn_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Transcript file not found: {path}")

    current_cols: list[str] = []
    steps: list[dict[str, Any]] = []
    cur_step: dict[str, Any] | None = None
    last_coupled_residuals: dict[str, Any] | None = None
    divergence_flags: list[str] = []
    fatal_signals: dict[str, int] = {}
    non_finite_flag_count = 0
    non_finite_row_count = 0
    pathology_counts: dict[str, int] = {}
    pathology_samples: dict[str, str] = {}
    residual_row_count = 0

    def _ensure_step(step_idx: int | None = None, flow_time_s: float | None = None) -> dict[str, Any]:
        nonlocal cur_step
        if cur_step is None:
            cur_step = {
                "step_index": step_idx if step_idx is not None else len(steps) + 1,
                "flow_time_s": flow_time_s,
                "inner_iterations": 0,
                "converged": False,
                "last_iter": None,
                "last_residuals": None,
            }
            steps.append(cur_step)
        else:
            if step_idx is not None:
                cur_step["step_index"] = step_idx
            if flow_time_s is not None:
                cur_step["flow_time_s"] = flow_time_s
        return cur_step

    def _start_new_step(step_idx: int | None = None, flow_time_s: float | None = None) -> dict[str, Any]:
        nonlocal cur_step
        if cur_step is not None and cur_step["inner_iterations"] == 0 and cur_step["flow_time_s"] is None:
            if step_idx is not None:
                cur_step["step_index"] = step_idx
            if flow_time_s is not None:
                cur_step["flow_time_s"] = flow_time_s
            return cur_step
        cur_step = {
            "step_index": step_idx if step_idx is not None else len(steps) + 1,
            "flow_time_s": flow_time_s,
            "inner_iterations": 0,
            "converged": False,
            "last_iter": None,
            "last_residuals": None,
        }
        steps.append(cur_step)
        return cur_step

    time_at_end = False
    repeated_rows = 0
    marker_iter: int | None = None
    pending_echo: int | None = None
    evidence_errors: set[str] = set()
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

            m_ft = _FLOW_TIME_RE.search(line)
            if m_ft:
                if pending_echo is not None:
                    evidence_errors.add("echo_without_new_iteration")
                    pending_echo = None
                marker_iter = None
                ft = float(m_ft.group(1))
                st_no = int(m_ft.group(2)) if m_ft.group(2) else None
                if not math.isfinite(ft):
                    divergence_flags.append(f"non_finite_flow_time:{m_ft.group(1)}")
                else:
                    if cur_step is not None and cur_step["flow_time_s"] is None:
                        time_at_end = cur_step["inner_iterations"] > 0
                        cur_step["flow_time_s"] = ft
                        if st_no is not None:
                            cur_step["step_index"] = st_no
                    else:
                        _start_new_step(step_idx=st_no, flow_time_s=ft)
                continue

            m_ts = _TIME_STEP_ONLY_RE.match(line)
            if m_ts:
                if pending_echo is not None:
                    evidence_errors.add("echo_without_new_iteration")
                    pending_echo = None
                marker_iter = None
                st_no = int(m_ts.group(1))
                _start_new_step(step_idx=st_no, flow_time_s=None)
                continue

            m_conv = _CONVERGED_ITER_RE.match(line)
            if m_conv:
                # A restart can echo both a full-budget row and the previous
                # step's convergence notice. Only the last real row can pass.
                if cur_step is not None and marker_iter == int(m_conv.group(1)):
                    cur_step["converged"] = True
                continue

            mh = _HEADER_RE.match(line)
            if mh:
                current_cols = mh.group(1).split()
                if len(set(current_cols)) != len(current_cols):
                    evidence_errors.add("duplicate_residual_column")
                continue

            if current_cols:
                toks = line.strip().split()
                timer = len(toks) >= 2 and re.fullmatch(r"\d+:\d+:\d+", toks[-2])
                if toks and (toks[0].isdigit() or timer and toks[-1].isdigit()):
                    # SP0 also emits a countdown between physical steps.
                    if re.fullmatch(r"\d+ more time steps?\.?", line.strip(), re.IGNORECASE):
                        continue
                    if (not toks[0].isdigit() or len(toks) < len(current_cols) + 1
                            or max_iter_per_step is not None and (
                                len(toks) != len(current_cols) + 3 or not toks[-1].isdigit() or not timer)):
                        evidence_errors.add("incomplete_iteration_row")
                        marker_iter = None
                        continue
                    row_tokens = toks[1 : 1 + len(current_cols)]
                    if all(_NUM_RE.match(t) or _NON_FINITE_RE.match(t) for t in row_tokens):
                        iter_no = int(toks[0])
                        marker_iter = None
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
                            if any(value < 0 for value in vals.values()):
                                evidence_errors.add("negative_residual")
                            # SP0 echoes the previous final row at the next step's
                            # full iteration budget, also at a transcript boundary.
                            start = cur_step is None or not cur_step["inner_iterations"] or (
                                time_at_end and cur_step["flow_time_s"] is not None
                            )
                            previous = last_coupled_residuals or previous_residuals
                            duplicate = previous is not None and iter_no == previous["iter"]
                            full_budget = (
                                max_iter_per_step is not None and toks[-1].isdigit()
                                and int(toks[-1]) == max_iter_per_step
                            )
                            if start and (full_budget or (max_iter_per_step is None and duplicate)):
                                if pending_echo is not None or (previous is not None and (
                                        not duplicate or vals != previous["values"])):
                                    evidence_errors.add("inconsistent_iteration_echo")
                                pending_echo = iter_no
                                repeated_rows += 1
                                continue
                            # In a monitored run each real iteration consumes one unit of
                            # the per-step budget. Missing report rows cannot count as a fast stop.
                            if max_iter_per_step is not None:
                                done = 0 if start else cur_step["inner_iterations"]
                                if done >= max_iter_per_step or int(toks[-1]) != max_iter_per_step - done - 1:
                                    evidence_errors.add("iteration_budget_mismatch")
                            # A transcript can omit the echo. The iteration counter
                            # still advances from the last real row across steps and batches.
                            if max_iter_per_step is not None or previous_residuals is not None:
                                prior = previous["iter"] if previous is not None else pending_echo
                                if prior is not None and iter_no != prior + 1:
                                    evidence_errors.add("iteration_sequence_mismatch")
                            pending_echo = None
                            residual_row_count += 1
                            record = {"iter": iter_no, "columns": list(current_cols), "values": vals}
                            last_coupled_residuals = record
                            # Fluent can print the time marker after each converged block.
                            if time_at_end and cur_step is not None and cur_step["flow_time_s"] is not None:
                                _start_new_step()
                            st = _ensure_step()
                            st["inner_iterations"] += 1
                            st["converged"] = False
                            marker_iter = iter_no
                            st["last_iter"] = iter_no
                            st["last_residuals"] = vals
                    else:
                        marker_iter = None
                        evidence_errors.add("invalid_residual_row")

    if pending_echo is not None:
        evidence_errors.add("echo_without_new_iteration")
    # Drop any trailing placeholder step that recorded neither iterations nor flow_time
    steps = [s for s in steps if s["inner_iterations"] > 0 or s["flow_time_s"] is not None]
    flow_times = [s["flow_time_s"] for s in steps if s["flow_time_s"] is not None]
    unconverged_steps = [s["step_index"] for s in steps if not s["converged"]]
    pathology_warnings = {
        k: {"count": pathology_counts[k], "sample": pathology_samples[k]}
        for k in sorted(pathology_counts.keys())
    }
    return {
        "path": str(path),
        "residual_row_count": residual_row_count,
        "time_step_count": len(steps),
        "repeated_initial_rows": repeated_rows,
        "flow_time_start_s": flow_times[0] if flow_times else None,
        "flow_time_end_s": flow_times[-1] if flow_times else None,
        "steps": steps,
        "iteration_evidence_errors": sorted(evidence_errors),
        "all_steps_converged": bool(steps) and not (
            unconverged_steps or evidence_errors or divergence_flags or fatal_signals or non_finite_row_count
        ),
        "unconverged_steps": unconverged_steps,
        "last_coupled_residuals": last_coupled_residuals,
        "divergence_flags": divergence_flags,
        "fatal_signals": fatal_signals,
        "non_finite_row_count": non_finite_row_count,
        "pathology_warnings": pathology_warnings,
    }


def stage_result(output: Path, limit: int):
    def validate(row):
        if any(value < 0 for value in row['values'].values()):
            raise ValueError('nan_or_inf')
        if len(row['columns']) != len(row['values']):
            raise ValueError('Duplicate iteration residual column')

    record = parse_fluent_trn(output, on_residual=validate)
    last = record['last_coupled_residuals'] or record['last_species_residual']
    for reason in ('negative_cell_volume', 'license_lost'):
        if reason in record['fatal_signals']:
            raise ValueError(reason)
    if record['divergence_flags']:
        raise ValueError('nan_or_inf' if record['non_finite_row_count'] else 'divergence')
    if not last:
        raise ValueError('Missing residual history')
    # Fluent may print a pre-existing row at restart. Only a decrease in the remaining
    # iteration counter demonstrates actual work in this stage.
    row = re.compile(r'^\s*(\d+)\s+.+\s+\d+:\d+:\d+\s+(\d+)\s*$')
    stop = re.compile(r'^\s*!\s*(\d+)\s+solution is converged')
    previous = None
    remaining = limit
    converged_at = None
    rows = 0
    with output.open(encoding='utf-8', errors='replace') as stream:
        for line in stream:
            if match := stop.match(line):
                converged_at = int(match[1])
            if match := row.match(line):
                index, left = map(int, match.groups())
                if (remaining - left not in (0, 1)
                        or previous is not None and (index != previous + 1 or left != remaining - 1)):
                    raise ValueError('Inconsistent Fluent iteration progress')
                rows += 1
                previous, remaining = index, left
    if rows != record['residual_row_count']:
        raise ValueError('Incomplete iteration residual rows')
    completed = limit - remaining
    converged = previous is not None and previous == converged_at
    if previous != last['iter'] or completed <= 0 or (remaining and not converged):
        raise ValueError('Incomplete iteration history without verified convergence')
    return {'completed': completed, 'initial_iteration': previous - completed, 'last': last,
            'stop': 'converged' if converged else 'iteration_limit', 'pathology': record['pathology_warnings']}
