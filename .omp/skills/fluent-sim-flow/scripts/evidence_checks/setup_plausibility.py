"""Order-of-magnitude comparison of read-back setup values against cfd_calc estimates.

A miss is a precheck finding. This module never changes a boundary value and
never awards a physical PASS.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
from evidence_checks import artifact_path

DEFAULT_DECADES = 1.0

VARIABLES = (
    "velocity",
    "k",
    "epsilon",
    "omega",
    "intensity",
    "viscosity_ratio",
    "operating_pressure",
    "gravity",
)
def _magnitude(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if isinstance(value, (list, tuple)) and value:
            nums = [float(item) for item in value if isinstance(item, (int, float)) and not isinstance(item, bool)]
            if len(nums) != len(value):
                return None
            return math.sqrt(sum(item * item for item in nums))
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return abs(number)
def check_setup_plausibility(
    observed: dict[str, Any],
    estimates: dict[str, Any],
    *,
    decades: float = DEFAULT_DECADES,
    per_variable: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Compare read-back values to estimates. Missing keys are skipped, not invented."""
    if not math.isfinite(decades) or decades < 0:
        raise ValueError("decades must be a nonnegative finite number")
    findings: list[dict[str, Any]] = []
    limits = per_variable or {}
    for name in VARIABLES:
        if name not in observed or name not in estimates:
            continue
        obs = _magnitude(observed[name])
        est = _magnitude(estimates[name])
        limit = float(limits.get(name, decades))
        if obs is None or est is None or est == 0.0 or not math.isfinite(limit):
            findings.append(_finding(
                name, observed[name], estimates[name], None, None,
                f"{name} 无法做有限的量级比较",
            ))
            continue
        ratio = obs / est
        if ratio <= 0.0 or not math.isfinite(ratio):
            findings.append(_finding(name, obs, est, ratio, None, f"{name} 符号或数值不是正的有限量"))
            continue
        span = abs(math.log10(ratio))
        if span > limit:
            findings.append(_finding(
                name, obs, est, ratio, span,
                f"{name} 与 cfd_calc 估算相差 {span:.2f} 个数量级，超过冻结带宽 ±{limit:g}",
            ))
    obs_units = observed.get("unit_system")
    est_units = estimates.get("unit_system")
    if obs_units and est_units and str(obs_units) != str(est_units):
        findings.append({
            "id": "plausibility-unit-system",
            "severity": "major",
            "variable": "unit_system",
            "observed": obs_units,
            "estimate": est_units,
            "ratio": None,
            "decades": None,
            "claim": f"单位制读回值 {obs_units} 与估算假定 {est_units} 不一致",
            "action_required": "fresh-solve 前需要人工或上游 decision 确认；本检查不改值",
            "evidence_path": "derived/setup_plausibility.json",
        })
    return {"schema_version": 1, "decades": decades, "findings": findings}
def _finding(name: str, observed: Any, estimate: Any, ratio: float | None,
             span: float | None, claim: str) -> dict[str, Any]:
    return {
        "id": f"plausibility-{name}",
        "severity": "major",
        "variable": name,
        "observed": observed,
        "estimate": estimate,
        "ratio": ratio,
        "decades": span,
        "claim": claim,
        "action_required": "fresh-solve 前需要人工或上游 decision 确认；本检查不改值",
        "evidence_path": "derived/setup_plausibility.json",
    }

_COVERING_DECISIONS = frozenset({"approved", "escalated-to-human"})
def decisions_from_reviews(run_dir: Path) -> list[dict[str, Any]]:
    """Read decisions from review handoffs. Malformed files are skipped."""
    reviews = artifact_path(Path(run_dir), "reviews")
    if not reviews.is_dir():
        return []
    collected: list[dict[str, Any]] = []
    for path in sorted(reviews.glob("*-handoff.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        decisions = payload.get("decisions") if isinstance(payload, dict) else None
        if not isinstance(decisions, list):
            continue
        for entry in decisions:
            if isinstance(entry, dict):
                collected.append(entry)
    return collected
def _covered(finding_id: str, decisions: list[Any]) -> bool:
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        if decision.get("status") not in _COVERING_DECISIONS:
            continue
        ids = decision.get("finding_ids")
        if isinstance(ids, list) and finding_id in ids:
            return True
        if decision.get("topic") in {finding_id, "setup-plausibility"}:
            return True
    return False
def pre_solve_disposition(
    report: dict[str, Any],
    decisions: list[Any],
    observed: dict[str, Any],
) -> dict[str, Any]:
    """Major findings block until approved or escalated-to-human. observed is copied, not edited."""
    snapshot = dict(observed)
    uncovered: list[str] = []
    for finding in report.get("findings") or []:
        if not isinstance(finding, dict) or finding.get("severity") != "major":
            continue
        finding_id = str(finding.get("id") or "")
        if not _covered(finding_id, decisions):
            uncovered.append(finding_id)
    return {"allowed": not uncovered, "uncovered": uncovered, "observed": snapshot}
def assert_setup_allows_iteration(run_dir: Path, *, resume: bool = False) -> None:
    """Fresh-solve needs the plausibility file before iteration. Resume does not. Values stay unchanged."""
    path = artifact_path(Path(run_dir), "derived/setup_plausibility.json")
    if not path.is_file():
        if resume:
            return
        raise RuntimeError(
            "fresh-solve blocks iteration until derived/setup_plausibility.json exists; "
            "no residual series was written"
        )
    report = json.loads(path.read_text(encoding="utf-8"))
    observed: dict[str, Any] = {}
    for finding in report.get("findings") or []:
        if isinstance(finding, dict) and finding.get("variable"):
            observed[str(finding["variable"])] = finding.get("observed")
    before = dict(observed)
    disposition = pre_solve_disposition(report, decisions_from_reviews(run_dir), observed)
    if disposition["observed"] != before:
        raise RuntimeError("setup plausibility changed a read-back value")
    if not disposition["allowed"]:
        names = ", ".join(disposition["uncovered"])
        raise RuntimeError(
            "setup plausibility blocks iteration until a decision covers "
            f"{names}; values were not changed"
        )
