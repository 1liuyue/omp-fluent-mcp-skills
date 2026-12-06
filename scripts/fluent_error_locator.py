"""Fluent Error Locator & deterministic single-variable recovery decision tree (M2).

Builds on ``.omp/skills/fluent-sim-flow/scripts/diagnose_transcript.py`` without
modifying the portable skill budget. Maps transcript signatures, residual
trajectories, and optional wall-resolution audits to structured root causes,
checkpoint rollback directives, and single-variable numerical adjustments
compatible with ``cfd-corrector`` and ``sim-dashboard``.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DIAG_SCRIPT = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts" / "diagnose_transcript.py"


def _load_diagnose_module():
    spec = importlib.util.spec_from_file_location("omp_diagnose_transcript", DIAG_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {DIAG_SCRIPT}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _detect_continuity_oscillation(rows: list[dict[str, Any]], target: float) -> dict[str, Any] | None:
    vals = [r.get("continuity") for r in rows if isinstance(r.get("continuity"), (int, float))]
    if len(vals) < 6:
        return None
    tail = vals[-min(20, len(vals)) :]
    if tail[-1] <= target:
        return None
    # Count sign reversals in consecutive differences
    diffs = [tail[i + 1] - tail[i] for i in range(len(tail) - 1)]
    flips = sum(1 for i in range(len(diffs) - 1) if diffs[i] * diffs[i + 1] < 0)
    ratio = max(tail) / max(min(tail), 1e-30)
    if flips >= 3 and ratio >= 1.3:
        return {
            "window": len(tail),
            "flips": flips,
            "min": min(tail),
            "max": max(tail),
            "last": tail[-1],
            "target": target,
        }
    return None


def _detect_stalled_continuity(rows: list[dict[str, Any]], target: float) -> dict[str, Any] | None:
    vals = [r.get("continuity") for r in rows if isinstance(r.get("continuity"), (int, float))]
    if len(vals) < 10:
        return None
    tail = vals[-min(20, len(vals)) :]
    if tail[-1] <= target:
        return None
    spread = (max(tail) - min(tail)) / max(tail[-1], 1e-30)
    if spread < 0.08:
        return {"window": len(tail), "last": tail[-1], "spread_rel": spread, "target": target}
    return None


def locate_errors(
    transcript_path: Path,
    *,
    wall_json: Path | None = None,
    continuity_target: float = 1e-4,
    current_urf_p: float = 0.30,
    current_dt_s: float | None = None,
    encoding: str = "gbk",
) -> dict[str, Any]:
    diag_mod = _load_diagnose_module()
    text, used_enc = diag_mod.decode_transcript(transcript_path, preferred=encoding)
    fields, rows = diag_mod.parse_residuals(text)

    findings: list[dict[str, Any]] = []
    recommendations: list[dict[str, Any]] = []
    verdict = "proceed"
    allow_numeric_tuning = True

    def add_finding(fid: str, severity: str, category: str, claim: str, action: str) -> None:
        findings.append(
            {
                "id": fid,
                "severity": severity,
                "category": category,
                "claim": claim,
                "evidence_path": str(transcript_path),
                "action_required": action,
            }
        )

    # 1. License / resource failure (hard escalate)
    if diag_mod.LICENSE_RE.search(text):
        verdict = "escalate"
        allow_numeric_tuning = False
        add_finding(
            "EL-01",
            "blocker",
            "license_failure",
            "检测到 Ansys 许可证错误或并发上限，严禁通过数值调参绕过。",
            "转入 ansys-license-recovery 排查许可服务，保留原始错误日志。",
        )

    # 2. Negative cell volume (hard escalate to mesh)
    if diag_mod.NEG_VOL_RE.search(text):
        verdict = "escalate"
        allow_numeric_tuning = False
        add_finding(
            "EL-02",
            "blocker",
            "negative_cell_volume",
            "检测到负体积网格单元（negative cell volume），属于几何/网格拓扑缺陷。",
            "停止求解并升级人工修复网格，严禁调整松弛因子掩盖。",
        )

    # 3. v242 SP0 known pm/boundaries defect (triggered by passing inactive physics=)
    if diag_mod.PM_BOUNDARIES_RE.search(text):
        add_finding(
            "EL-03",
            "major",
            "sp0_pm_boundaries_defect",
            "命中 Fluent 2024 R2 SP0 build 10192 pm/boundaries 缺陷（向 results.report.fluxes.* 传入非激活 physics= 参数触发）。",
            "移除 physics= 参数（单相算例一并省略非激活 domain=）或改用 MCP compute_boundary_flux 获取原生 flux-report；仅在原生路线仍不可用时再降级至 compute_surface_integral + precision_disclosure。",
        )

    # 4. Floating point exception or AMG divergence
    amg_hit = diag_mod.AMG_DIV_RE.search(text)
    fpe_hit = diag_mod.FPE_RE.search(text)
    if amg_hit or fpe_hit:
        if verdict != "escalate":
            verdict = "rollback-and-tune"
        next_urf = max(0.15, round(current_urf_p - 0.10, 2))
        add_finding(
            "EL-04",
            "blocker",
            "amg_or_fpe_divergence",
            f"检测到数值发散（AMG={bool(amg_hit)}, FPE={bool(fpe_hit)}）。",
            f"自动回退最近有效检查点；单变量试验下调压力松弛因子 {current_urf_p} -> {next_urf}"
            + (f" 或减半自适应时间步 {current_dt_s} -> {current_dt_s / 2:.4g} s" if current_dt_s else "")
            + "，探索初期保持线性求解器内迭代容差 1e-2。",
        )
        if allow_numeric_tuning:
            recommendations.append(
                {
                    "action": "rollback_checkpoint_and_step_urf_p",
                    "rollback_checkpoint": "last_good_checkpoint",
                    "single_variable": "solver.urf.pressure",
                    "before": current_urf_p,
                    "after": next_urf,
                    "transient_dt_halving": (
                        {"before_s": current_dt_s, "after_s": current_dt_s / 2.0} if current_dt_s else None
                    ),
                    "linear_solver_rel_tol_schedule": {"explore": "1e-2", "converge": "1e-4"},
                }
            )

    # 5. Continuity oscillation
    osc = _detect_continuity_oscillation(rows, continuity_target)
    if osc is not None:
        if verdict == "proceed":
            verdict = "rollback-and-tune"
        next_urf = max(0.15, round(current_urf_p - 0.10, 2))
        add_finding(
            "EL-05",
            "major",
            "continuity_oscillation",
            f"末尾 {osc['window']} 步连续性残差震荡（翻转 {osc['flips']} 次，末值 {osc['last']:.3e} > 判据 {continuity_target:.1e}）。",
            f"回退最近检查点并单步下调压力松弛因子 {current_urf_p} -> {next_urf}；平稳后再将线性容差由 1e-2 收紧至 1e-4。",
        )
        if allow_numeric_tuning and not recommendations:
            recommendations.append(
                {
                    "action": "rollback_checkpoint_and_step_urf_p",
                    "rollback_checkpoint": "last_good_checkpoint",
                    "single_variable": "solver.urf.pressure",
                    "before": current_urf_p,
                    "after": next_urf,
                    "linear_solver_rel_tol_schedule": {"explore": "1e-2", "converge": "1e-4"},
                }
            )

    # 6. Turbulent viscosity clipping
    clips = diag_mod.CLIP_RE.findall(text)
    if clips:
        max_cells = max(int(c[1]) for c in clips)
        add_finding(
            "EL-06",
            "minor",
            "turbulent_viscosity_clipping",
            f"出现湍流黏度比截断（最多涉及 {max_cells} 个单元）。",
            "核查入口湍流强度/尺度与局部劣质网格，必要时单变量检查离散格式限制器。",
        )

    # 7. Reversed flow on outlet
    rev = diag_mod.REVERSED_RE.findall(text)
    if rev:
        add_finding(
            "EL-07",
            "minor",
            "outlet_reversed_flow",
            f"检测到出口/边界回流（共 {len(rev)} 次记录，末次 {rev[-1][0]} faces on {rev[-1][1].strip()}）。",
            "检查出口延伸长度与压力边界口径，不得单靠压低松弛因子掩盖物理回流。",
        )

    # 8. Optional wall y* audit
    if wall_json is not None and wall_json.is_file():
        wdata = json.loads(wall_json.read_text(encoding="utf-8"))
        ymax = wdata.get("max") or wdata.get("ystar_max")
        ymin = wdata.get("min") or wdata.get("ystar_min")
        if (isinstance(ymax, (int, float)) and ymax > 500) or (isinstance(ymin, (int, float)) and ymin < 15):
            verdict = "escalate"
            allow_numeric_tuning = False
            add_finding(
                "EL-08",
                "major",
                "wall_ystar_out_of_range",
                f"近壁 y* 范围 [{ymin}, {ymax}] 超出标准壁面函数典型适用区间（15–500）。",
                "属于近壁网格/壁面模型问题，升级人工审定边界层网格方案，禁止靠调 URF 蒙混。",
            )

    # 9. Stalled convergence
    if osc is None and verdict == "proceed":
        stall = _detect_stalled_continuity(rows, continuity_target)
        if stall is not None:
            verdict = "revise"
            add_finding(
                "EL-09",
                "major",
                "stalled_convergence",
                f"末尾 {stall['window']} 步连续性残差停滞于 {stall['last']:.3e}（相对波动 {stall['spread_rel']:.3f}），仍高于 {continuity_target:.1e}。",
                "核查离散格式（如压力插值与动量格式）及独立物理量监控曲线，不以单点残差宣称收敛。",
            )

    return {
        "schema_version": 1,
        "tool": "fluent_error_locator.py",
        "transcript": str(transcript_path),
        "encoding_used": used_enc,
        "residual_fields": fields,
        "parsed_iterations": len(rows),
        "verdict": verdict,
        "allow_numeric_tuning": allow_numeric_tuning,
        "findings": findings,
        "recommendations": recommendations,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("transcript", type=Path)
    parser.add_argument("--wall-json", type=Path, default=None)
    parser.add_argument("--continuity-target", type=float, default=1e-4)
    parser.add_argument("--urf-p", type=float, default=0.30)
    parser.add_argument("--dt", type=float, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    result = locate_errors(
        args.transcript.resolve(),
        wall_json=args.wall_json.resolve() if args.wall_json else None,
        continuity_target=args.continuity_target,
        current_urf_p=args.urf_p,
        current_dt_s=args.dt,
    )
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
