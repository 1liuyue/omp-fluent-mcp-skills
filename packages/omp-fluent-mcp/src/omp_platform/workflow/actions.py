"""Single public registry for read-only workflow actions and their documentation."""
import inspect

from . import planning, studies
from .health import simulation_health, convergence_report

PREFLIGHT = {
    "plan_simulation": planning.plan_simulation,
    "validate_simulation_plan": planning.validate_simulation_plan,
    "estimate_simulation_cost": planning.estimate_simulation_cost,
    "operating_scales": planning.operating_scales,
    "compare_setup": planning.compare_setup,
    "diagnose_fluent_startup": planning.diagnose_fluent_startup,
    "recommend_mesh_refinement": studies.recommend_mesh_refinement,
    "plan_parameter_study": studies.parameter_study,
}


def generate_simulation_report(**kwargs):
    report = convergence_report(**kwargs)
    lines = ["# Steady evidence review", "", f"Iteration {report['iteration']}",
             f"Overall **{report['overall']}**", "", report["definition"], "",
             "| Check | Value | Limit | Status |", "|---|---|---|---|"]
    for key, item in report["checks"].items():
        name = key.replace("|", "/").replace("\n", " ")
        value = item["value"] if item["value"] is not None else "unknown"
        lines.append(f"| {name} | {value} | {item['limit']} | {item['status']} |")
    lines.extend(["", report.get("reason", ""), report["recommended_next_action"], report["scope"]])
    return {**report, "markdown": "\n".join(lines)}


AUDIT = {
    "get_simulation_health": simulation_health,
    "get_convergence_report": convergence_report,
    "generate_simulation_report": generate_simulation_report,
    "next_step": planning.next_step,
    "compare_runs": studies.compare_runs,
    "explain_failure": planning.explain_failure,
    "grid_study": studies.grid_study,
    "estimate_uncertainty": studies.estimate_uncertainty,
    "query_simulation_history": studies.query_simulation_history,
}


def describe_actions():
    def describe(mapping):
        return {k: str(inspect.signature(simulation_health if f in (
            convergence_report, generate_simulation_report) else f)) for k, f in mapping.items()}
    return {"status": "ok", "cfd_preflight": describe(PREFLIGHT), "cfd_audit_run": describe(AUDIT),
            "scope": "Workflow extensions only. Read-only supplied evidence. No grants or Fluent writes."}
