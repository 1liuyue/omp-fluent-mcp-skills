"""Side-effect-free plans and progress projections over the versioned contract."""
import hashlib
import json
import math
import re

from ..checks.gate_table import CONTRACT_REVISION, STEPS_PATH, default_contract
from ..physics_oracle import check_reynolds_and_regime
from .health import integer, positive, validate_criteria


def digest(value):
    raw = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compare_setup(*, before, after):
    def walk(left, right, prefix=""):
        for key in sorted(set(left) | set(right)):
            path = prefix + "/" + key.replace("~", "~0").replace("/", "~1")
            if key in left and key in right:
                if isinstance(left[key], dict) and isinstance(right[key], dict):
                    yield from walk(left[key], right[key], path)
                    continue
                if digest(left[key]) == digest(right[key]):
                    continue
            yield dict(path=path, before=left.get(key), after=right.get(key),
                       change="add" if key not in left else "remove" if key not in right else "replace")
    return {"status": "ok", "changes": list(walk(before, after))}


def estimate_simulation_cost(*, cells, iterations, bytes_per_cell, seconds_per_million_cells,
                             checkpoint_bytes, checkpoints=2):
    """Calibration is supplied by the caller for the same solver and hardware."""
    integer(cells, "cells")
    integer(iterations, "iterations")
    integer(checkpoints, "checkpoints")
    return dict(status="ok", estimated_ram_bytes=cells * positive(bytes_per_cell, "bytes_per_cell"),
                checkpoint_disk_bytes=checkpoints * positive(checkpoint_bytes, "checkpoint_bytes"),
                estimated_s=cells * iterations / 1e6 * positive(seconds_per_million_cells, "seconds_per_million_cells"),
                basis="caller calibration per iteration, excludes startup, safety margin and postprocessing")


def operating_scales(*, rho, velocity, diameter, mu, area, sound_speed=None, cp=None,
                     conductivity=None, beta=None, delta_t=None, gravity=9.80665):
    for key, value in locals().copy().items():
        if value is not None:
            positive(value, key)
    re = rho * velocity * diameter / mu
    result = dict(status="ok", reynolds=re, dynamic_pressure_Pa=0.5*rho*velocity**2,
                  mass_flow_kg_s=rho*velocity*area,
                  mach=velocity/sound_speed if sound_speed else None,
                  prandtl=cp*mu/conductivity if cp and conductivity else None,
                  grashof=gravity*beta*delta_t*diameter**3/(mu/rho)**2 if beta and delta_t else None)
    result["internal_flow_hint"] = check_reynolds_and_regime(
        rho=rho, velocity=velocity, diameter=diameter, mu=mu).to_dict()
    return result


def plan_simulation(*, objective, inputs, criteria, budget, physics, before, after,
                    mode="fresh-solve", time_model="steady"):
    """Request-bound preview. Does not confer a Permission Grant."""
    if not isinstance(objective, str) or not objective.strip() or mode not in {"resume", "fresh-solve", "setup"}:
        raise ValueError("objective and a supported mode are required")
    if not isinstance(inputs, dict) or not inputs or not all(
            name and isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for name, v in inputs.items()):
        raise ValueError("inputs must map input roles to lowercase SHA-256")
    if mode == "resume" and not {"case", "data"} <= inputs.keys():
        raise ValueError("resume requires paired case and data digests")
    if time_model != "steady":
        raise ValueError("steady planner only, use the transient workflow")
    validate_criteria(criteria)
    for key in ("max_iterations", "max_seconds", "max_attempts"):
        integer(budget.get(key), key)
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("before and after must be settings objects")
    scales = operating_scales(**physics)
    warnings = []
    if scales["mach"] is None:
        warnings.append("speed of sound unknown, check compressibility")
    elif scales["mach"] >= 0.3:
        warnings.append("review compressibility and energy model before approval")
    steps = [step._asdict() for step in default_contract().steps.values()]
    spec = dict(objective=objective, mode=mode, inputs=inputs, criteria=criteria,
                time_model=time_model, budget=budget, physics=physics, before=before, after=after)
    plan = dict(request=spec, revision=CONTRACT_REVISION, steps=steps,
                steps_sha256=hashlib.sha256(STEPS_PATH.read_bytes()).hexdigest(),
                changes=compare_setup(before=before, after=after)["changes"], scales=scales,
                warnings=warnings, preserve_solution=mode == "resume",
                write_route="cfd-runner/apply_cfd_transaction", requires_checkpoint=True)
    return dict(status="ok", dry_run=True, plan=plan, plan_sha256=digest(plan), authorized=False)


def validate_simulation_plan(*, plan, plan_sha256, current_inputs, current_setup):
    actual = plan_simulation(**plan["request"])
    valid = (actual["plan_sha256"] == plan_sha256 == digest(plan)
             and current_inputs == plan["request"]["inputs"]
             and digest(current_setup) == digest(plan["request"]["before"]))
    return dict(status="ok", matches=valid, authorized=False,
                next_action="review_and_request_grant" if valid else "replan")


def next_step(*, plan, plan_sha256, completed, elapsed_s, iterations, attempts, failure=None):
    """Project a contiguous chain of supplied receipts, never issue an approval."""
    if plan_sha256 != digest(plan) or plan_sha256 != plan_simulation(**plan["request"])["plan_sha256"]:
        raise ValueError("stale plan")
    steps = plan["steps"]
    if not isinstance(completed, list) or len(completed) > len(steps):
        raise ValueError("invalid receipt list")
    for step, receipt in zip(steps, completed):
        if (receipt.get("id") != step["id"] or receipt.get("verdict") != "EVIDENCE-COMPLETE"
                or receipt.get("plan_sha256") != plan_sha256
                or not set(step["evidence"]) <= set(receipt.get("evidence", []))):
            raise ValueError("missing, stale or out-of-order evidence")
    for key, val in (("iterations", iterations), ("attempts", attempts)):
        integer(val, key, 0)
    if type(elapsed_s) not in (int, float) or not math.isfinite(elapsed_s) or elapsed_s < 0:
        raise ValueError("invalid elapsed_s")
    if len(completed) == len(steps):
        return dict(status="ok", state="REVIEW" if not failure else "STOP", authorized=False)
    step = steps[len(completed)]
    budget = plan["request"]["budget"]
    stop = (elapsed_s >= budget["max_seconds"] or attempts >= budget["max_attempts"]
            or (step["id"] == "execute_solve" and iterations >= budget["max_iterations"]))
    state = "STOP" if stop else "RECOVERY" if failure else "PENDING"
    return dict(status="ok", state=state, step=step, authorized=False,
                remaining_iterations=max(0, budget["max_iterations"]-iterations),
                recovery=step["recovery"] if failure else None)


def diagnose_fluent_startup(*, message="", winerror=None, stage="unknown"):
    """Classify supplied diagnostics without echoing potentially private text."""
    text = str(message).lower()
    cases = [
        (winerror == 623 or "winerror 623" in text or "dll 重定位" in text, "dll_load_failed", "inspect_native_launch"),
        (winerror == 2 or "winerror 2" in text, "executable_missing", "check_v242_path"),
        (winerror is not None, "process_creation_failed", "inspect_windows_error"),
        (any(t in text for t in ("license checkout", "ansyslmd", "flexnet")), "license_checkout_failed", "inspect_license"),
        ("profile" in text and any(t in text for t in ("mismatch","stale")), "profile_mismatch", "verify_profile"),
        ("mpi" in text and "fail" in text, "mpi_start_failed", "check_parallel_runtime"),
        ("timeout" in text or "timed out" in text, "startup_timeout", "poll_session_status"),
    ]
    code, action = next(((c, a) for match, c, a in cases if match), ("unknown", "inspect_sanitized_diagnostics"))
    return dict(status="ok", category=code, stage=stage, next_action=action, winerror=winerror)


def explain_failure(*, symptom, attempts=0, max_attempts=2, checkpoint=None, improved=None):
    integer(attempts, "attempts", 0)
    integer(max_attempts, "max_attempts")
    route = {"negative_cell_volume": "repair_mesh", "license": "diagnose_license",
             "memory": "replan_resources", "non_finite": "inspect_last_valid_checkpoint",
             "backflow": "review_outlet_location", "temperature": "check_units_and_sources",
             "stale_monitor": "refresh_telemetry"}.get(symptom)
    trial = {"continuity": "pressure_relaxation", "turbulence": "turbulence_relaxation"}.get(symptom)
    can_trial = (trial and checkpoint and attempts < max_attempts
                 and (attempts == 0 or improved is True))
    return dict(status="ok", authorized=False, route=route or ("review_one_trial" if can_trial else "stop_for_review"),
                candidate_parameter=trial if can_trial else None,
                requires_readback=True, rollback_if_no_improvement=True)
