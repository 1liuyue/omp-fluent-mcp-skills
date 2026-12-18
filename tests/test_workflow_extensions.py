import json
import unittest

from omp_platform.workflow.actions import AUDIT, PREFLIGHT
from omp_platform.workflow.health import simulation_health
from omp_platform.workflow.planning import plan_simulation, validate_simulation_plan, next_step


def examples():
    criteria = dict(residuals={"continuity": 1e-3, "omega": 1e-4},
                    monitors={"dp": .01}, mass_relative_error=.001, window=2, windows=2)
    rows = [dict(iteration=i, residuals={"continuity": 1e-4, "omega": 1e-6},
                 monitors={"dp": 2.0}, mass_in_kg_s=1, mass_out_kg_s=-1) for i in range(1, 5)]
    return dict(samples=rows, criteria=criteria, iteration=4)


class Workflow(unittest.TestCase):
    def test_fail_closed(self):
        self.assertEqual(simulation_health(**examples())["overall"], "MET")
        for val, expected in ((float("nan"), "INVALID"), (None,"UNKNOWN"), (1e-2,"UNMET")):
            args = examples()
            args["samples"][0]["residuals"]["omega"] = val
            report = simulation_health(**args)
            self.assertEqual(report["overall"], expected)
            json.dumps(report, allow_nan=False)
        for field, value in (("iteration", 1), ("time_model","transient"), ("samples", [])):
            args = examples()
            args[field] = value
            self.assertEqual(simulation_health(**args)["overall"], "UNKNOWN")
        args = examples()
        args["samples"][-1]["mass_out_kg_s"] = 1
        self.assertEqual(simulation_health(**args)["overall"], "INVALID")
        args = examples()
        args["criteria"]["energy_relative_error"] = .01
        self.assertEqual(simulation_health(**args)["overall"], "UNKNOWN")
        args = examples()
        args["samples"][-1]["monitors"]["dp"] = 3
        self.assertEqual(simulation_health(**args)["overall"], "UNMET")

    def test_plan_binding_and_budget(self):
        inputs = {"mesh": "a"*64}
        preview = plan_simulation(objective="pressure loss", inputs=inputs, criteria=examples()["criteria"],
            physics=dict(rho=1, velocity=1, diameter=.01, mu=1e-3, area=.01),
            budget=dict(max_seconds=1, max_attempts=2, max_iterations=50), before={}, after={"v": 1})
        wire = json.loads(json.dumps(preview))
        kw = dict(plan=wire["plan"], plan_sha256=wire["plan_sha256"])
        self.assertTrue(validate_simulation_plan(**kw, current_setup={}, current_inputs=inputs)["matches"])
        self.assertFalse(validate_simulation_plan(**kw, current_setup={"v":2}, current_inputs=inputs)["matches"])
        self.assertEqual(next_step(**kw,completed=[],elapsed_s=1,iterations=0,attempts=0)["state"], "STOP")
        with self.assertRaises(ValueError):
            next_step(**kw,completed=[{}],elapsed_s=0,iterations=0,attempts=0)
        kw["plan"]["changes"] = []
        self.assertFalse(validate_simulation_plan(**kw, current_setup={}, current_inputs=inputs)["matches"])

    def test_recovery_and_diagnostics(self):
        self.assertEqual(PREFLIGHT["diagnose_fluent_startup"](winerror=623)["category"], "dll_load_failed")
        for symptom in ("negative_cell_volume","non_finite","license","memory","unknown"):
            self.assertIsNone(AUDIT["explain_failure"](symptom=symptom,checkpoint="c")["candidate_parameter"])
        self.assertIsNone(AUDIT["explain_failure"](symptom="continuity", attempts=2, checkpoint="c")["candidate_parameter"])
        self.assertTrue(AUDIT["explain_failure"](symptom="continuity",checkpoint="c")["candidate_parameter"])

    def test_study_budget(self):
        study = PREFLIGHT["plan_parameter_study"]
        points = dict(parameters={"a":[1,2],"b":[2,3]})
        jobs = study(**points)["pending"]
        self.assertEqual(len(study(**points,completed=[jobs[0]["point_id"]])["pending"]),3)
        with self.assertRaises(ValueError):
            study(**points,max_runs=3)
        self.assertIn("MET", AUDIT["generate_simulation_report"](**examples())["markdown"])
        self.assertEqual(AUDIT["estimate_uncertainty"](values=[1,3],unit="Pa",
                         independent_standard_components=[])["expanded"],2)
        self.assertTrue(PREFLIGHT["recommend_mesh_refinement"](cells=100,dim=3,negative_cells=1)["blocked"])
