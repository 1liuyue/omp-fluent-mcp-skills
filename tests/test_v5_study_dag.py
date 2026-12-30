"""Public v4 study contracts, offline compiler, real files and SQLite ledgers."""
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from omp_platform.ir import compile_case_graph
from omp_platform.studies import (
    Sampling, StudyDAG, StudyNode, Variable, apply_ir_patch, assess_warmstart,
    bo_nodes, doe_nodes, grid_study_nodes, study_gci, summarize_study_dag, time_step_nodes,
)
from omp_platform.verdicts import Verdict
from tests.test_v5_ir_v4 import conjugate, graph


SPEED = "/boundaries/supply/values/velocity"
PRESSURE = "/boundaries/exit/values/pressure"


def replace(path, value):
    return dict(op="replace", path=path, value=value)


class Materialization(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.project = Path(workspace.name)
        self.mesh = self.project / "inputs/domain.msh"
        self.mesh.parent.mkdir()
        self.mesh.write_bytes(b"registered mesh" * 8192)
        self.digest = hashlib.sha256(self.mesh.read_bytes()).hexdigest()
        self.manifest = self.mesh.parent / "input_manifest.json"
        self.manifest.write_text(json.dumps(dict(project_slug="offline", entries=[
            dict(rel_path="inputs/domain.msh", sha256=self.digest)])), encoding="utf-8")
        self.base = graph()
        self.base["source"]["sha256"] = self.digest

    def test_chain_inherits_patches_and_reopens_with_pinned_shared_inputs(self):
        dag = StudyDAG("chain", self.base, [
            StudyNode("last", [replace(PRESSURE, 50.)], "middle", sp="SP05"),
            StudyNode("root", sp="SP0"),
            StudyNode("middle", [replace(SPEED, 5.)], "root", sp="SP0"),
        ])
        self.assertEqual(dag.topological_order(), ["root", "middle", "last"])
        store = dag.materialize(self.project)
        rows = dag.read_nodes(self.project)
        self.assertEqual([row["warmstart_mode"] for row in rows],
                         ["cold_start_required", "direct_case_data", "direct_case_data"])
        audit = json.loads(rows[-1]["warmstart_audit_json"])
        self.assertTrue(audit["requires_micro_qualification"])
        self.assertEqual(audit["shared_inputs"], dict(
            input_manifest_sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest(),
            files={"inputs/domain.msh": self.digest}))
        last = json.loads((store.run_dir / "runs/last/case-graph.json").read_text(encoding="utf-8"))
        self.assertEqual(last["boundaries"]["supply"]["values"]["velocity"], 5.)
        self.assertEqual(last["boundaries"]["exit"]["values"]["pressure"], 50.)
        self.assertEqual(self.base["boundaries"]["supply"]["values"]["velocity"], 3.)
        self.assertFalse(any(p.name == "inputs" or p.suffix == ".msh" for p in store.run_dir.rglob("*")))
        for path in (self.manifest, self.mesh):
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.assertRaisesRegex(ValueError, "shared_input_drift"):
                dag.read_nodes(self.project)
            path.write_bytes(original)

    def test_cht_joint_patch_and_stored_lineage(self):
        base = conjugate()
        base["source"]["sha256"] = self.digest
        base["boundaries"]["supply"]["values"]["temperature_k"] = 300.
        base["sources"] = dict(heater=dict(kind="energy", region="shell", value=100.))
        patch = [replace("/boundaries/supply/values/temperature_k", 320.),
                 replace("/sources/heater/value", 150.),
                 replace("/topology/interfaces/contact/contact_resistance_m2_k_w", .003)]
        dag = StudyDAG("thermal", base, [StudyNode("a"), StudyNode("b", patch, "a")])
        store = dag.materialize(self.project)
        with closing(sqlite3.connect(store.db_path.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
        rows = {row["node_id"]: row for row in store.list_study_nodes(study_id="thermal")}
        self.assertEqual(set(rows), {"a", "b"})
        row = rows["b"]
        self.assertEqual(row["parent_node_id"], "a")
        self.assertEqual(json.loads(row["ir_patch_json"]), patch)
        self.assertEqual(row["ir_patch_sha256"], hashlib.sha256(row["ir_patch_json"].encode()).hexdigest())
        audit = json.loads(row["warmstart_audit_json"])
        self.assertEqual(audit["mode"], "direct_case_data")
        for name in ("a", "b"):
            raw = json.loads((store.run_dir / f"runs/{name}/case-graph.json").read_text(encoding="utf-8"))
            self.assertEqual(compile_case_graph(raw)["spec_sha256"],
                             json.loads(rows[name]["warmstart_audit_json"])["spec_sha256"])
        self.assertEqual(raw["boundaries"]["supply"]["values"]["temperature_k"], 320.)
        self.assertEqual(raw["sources"]["heater"]["value"], 150.)
        self.assertEqual(raw["topology"]["interfaces"]["contact"]["contact_resistance_m2_k_w"], .003)

    def test_same_node_names_cannot_rebind_a_study_or_its_run_specs(self):
        dag = StudyDAG("pinned", self.base, [StudyNode("a")])
        store = dag.materialize(self.project)
        other = StudyDAG("pinned", self.base, [StudyNode("a", [replace(SPEED, 7.)])])
        with self.assertRaises(ValueError):
            other.read_nodes(self.project)
        (store.run_dir / "runs/a/case-graph.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            dag.read_nodes(self.project)

    def test_late_failure_or_unregistered_source_publishes_nothing(self):
        for patch in ([replace("/physics/flow/solver", "bogus")],
                      [replace("/source/sha256", "b" * 64)],
                      [replace("/source/rel_path", "inputs/missing.msh"), replace(SPEED, 9.)]):
            dag = StudyDAG("invalid", self.base, [StudyNode("root"), StudyNode("child", patch, "root")])
            with self.assertRaises(ValueError):
                dag.materialize(self.project)
            self.assertFalse((self.project / "studies").exists())


class Restart(unittest.TestCase):
    def test_unsupported_equation_or_dimension_never_downgrades_explicit_requests(self):
        base = graph()
        for path, value in [
            ("/physics/flow/solver", "none"),
            ("/physics/flow/time_mode", "transient"),
            ("/topology/regions/core/kind", "solid"),
            ("/physics/species", dict(enabled=True, components=["a", "b"])),
            ("/physics/multiphase", dict(model="vof", phases=["a", "b"])),
            ("/source", dict(base["source"], dimension=2, two_dim_space="axisymmetric")),
        ]:
            with self.subTest(path=path):
                child = apply_ir_patch(base, [dict(op="add", path=path, value=value)])
                audit = assess_warmstart(base, child)
                self.assertEqual(audit["mode"], "cold_start_required")
                self.assertTrue(audit["reasons"])
                for mode in ("direct_case_data", "interpolation_restart"):
                    with self.assertRaises(ValueError):
                        assess_warmstart(base, child, requested_mode=mode)

    def test_case_data_contract_and_combined_transitions(self):
        base = graph()
        base["source"].update(kind="case_data", data_rel_path="inputs/state.dat", data_sha256="f"*64)
        child = deepcopy(base)
        child["physics"]["flow"]["time_mode"] = "transient"
        child["physics"]["thermal"]["enabled"] = True
        child["named_expressions"] = dict(speed=dict(expression="3 [m/s]"))
        child["boundaries"]["supply"]["values"]["velocity"] = dict(kind="expression", name="speed")
        child["source"]["allowed_transitions"] = ["steady_to_transient", "model_upgrade"]
        self.assertIn("undeclared:bc_expression_update", assess_warmstart(base, child)["reasons"])
        child["source"]["allowed_transitions"].append("bc_expression_update")
        self.assertEqual(assess_warmstart(base, child)["mode"], "direct_case_data")
        child["source"]["data_sha256"] = "d"*64
        self.assertEqual(assess_warmstart(base, child)["mode"], "cold_start_required")

    def test_regridding_requires_declaration_and_exact_request(self):
        base = graph()
        child = apply_ir_patch(base, [replace("/source/sha256", "c"*64)])
        self.assertEqual(assess_warmstart(base, child)["mode"], "cold_start_required")
        contract = dict(allowed_transitions=("mesh_interpolation_restart",))
        self.assertEqual(assess_warmstart(base, child, **contract)["mode"], "interpolation_restart")
        with self.assertRaises(ValueError):
            assess_warmstart(base, child, requested_mode="direct_case_data", **contract)
        with self.assertRaises(ValueError):
            assess_warmstart(base, base, requested_mode="interpolation_restart", **contract)

    def test_each_cross_host_or_sp_change_is_flagged(self):
        for kwargs in [dict(parent_sp="SP0", child_sp="SP05"),
                       dict(parent_host_fingerprint="host-a", child_host_fingerprint="host-b")]:
            audit = assess_warmstart(graph(), graph(), **kwargs)
            self.assertTrue(audit["cross_sp_host_change"])
            self.assertTrue(audit["requires_micro_qualification"])
        self.assertFalse(assess_warmstart(graph(), graph())["cross_sp_host_change"])


class StudyDesign(unittest.TestCase):
    def test_grid_refinement_and_gci_even_when_a_value_is_missing(self):
        base = graph()
        base["mesh_intent"] = dict(backend="gmsh", domain_extraction="direct_fluid",
                                   sizing=dict(min_size_m=.001, max_size_m=.04))
        sizes = [.04, .02, .01, .005]
        dag = StudyDAG("grids", base, grid_study_nodes(sizes))
        plan = dag.preflight()
        self.assertEqual([row["warmstart_audit"]["mode"] for row in plan.values()],
                         ["cold_start_required"] + ["interpolation_restart"]*3)
        metrics = {"grid-0": 116., "grid-1": 104., "grid-2": 101.}
        valid, gap = study_gci(dag, dict(zip(plan, sizes, strict=True)), metrics)
        self.assertEqual((valid["r21"], valid["r32"]), (2., 2.))
        self.assertAlmostEqual(valid["apparent_order_p"], 2.)
        self.assertAlmostEqual(valid["gci_fine_pct"], 125./101.)
        self.assertAlmostEqual(valid["asymptotic_ratio"], 101./104.)
        self.assertEqual(gap["verdict"], Verdict.UNKNOWN)
        self.assertEqual(gap["node_ids"], ["grid-1", "grid-2", "grid-3"])
        controls = [StudyNode(name, independent_label=name) for name in metrics]
        with self.assertRaises(ValueError):
            study_gci(StudyDAG("controls", base, controls), dict(zip(metrics, sizes)), metrics)

    def test_duration_and_nonintegral_steps(self):
        base = graph()
        base["physics"]["flow"]["time_mode"] = "transient"
        base["execution"] = dict(stages=[dict(iterations=20, time_step_s=.1, steps=10)])
        dag = StudyDAG("time", base, time_step_nodes(base, [.1, .05, .025]))
        stages = [row["spec"]["execution"]["stages"][0] for row in dag.preflight().values()]
        self.assertEqual([stage["steps"] for stage in stages], [10, 20, 40])
        for stage in stages:
            self.assertAlmostEqual(stage["steps"] * stage["time_step_s"], 1.)
        with self.assertRaises(ValueError):
            time_step_nodes(base, [.1, .03])

    def test_doe_and_advisory_batch_compile_to_real_nodes(self):
        sampling = Sampling(method="lhs", seed=11, count=4, goals=dict(loss=dict(direction="min")))
        variables = dict(u=Variable(role="supply", field="velocity_m_s", minimum=1., maximum=5.))
        paths = {"u": SPEED}
        nodes, report = doe_nodes(sampling, variables, {"loss": {}}, paths)
        self.assertEqual(report["rejected"], [])
        self.assertEqual(len(StudyDAG("lhs", graph(), nodes).preflight()), 4)
        samples = [dict(values={"u": u}, metrics={"loss": u**2}) for u in (1., 2., 3., 4.)]
        batch, audit = bo_nodes(paths, variables=variables, observed=samples, objective="loss", batch_size=2)
        plan = StudyDAG("next", graph(), batch).preflight()
        self.assertEqual(len(plan), 2)
        self.assertTrue(audit["surrogate_advisory_only"])
        for candidate in audit["candidates"]:
            actual = plan[candidate["name"]]["spec"]["boundaries"]["supply"]["values"]["velocity"]
            self.assertEqual(actual, candidate["values"]["u"])

    def test_pointer_escaping_arrays_and_forbidden_paths(self):
        base = dict(graph(), figures=[dict(panels=["p"])])
        result = apply_ir_patch(base, [
            dict(op="add", path="/acceptance/a~1b~0", value=1),
            dict(op="add", path="/figures/0/panels/-", value="q"),
            dict(op="add", path="/figures/0/panels/0", value="r"),
            dict(op="remove", path="/figures/0/panels/1")])
        self.assertEqual(result["acceptance"]["a/b~"], 1)
        self.assertEqual(result["figures"][0]["panels"], ["r", "q"])
        for path in ("/schema_version", "/confirmed", "/project_slug", "/origin", "", "bad",
                     "/figures/01", "/figures/2", "/figures/-1", "/figures/-", "/bad~2", "/missing"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                apply_ir_patch(base, [replace(path, 5)])

    def test_dependency_and_effective_intent_guards(self):
        for nodes in ([StudyNode("root"), StudyNode("root")],
                      [StudyNode("a", parent_node_id="missing")],
                      [StudyNode("a", parent_node_id="b"), StudyNode("b", parent_node_id="a")],
                      [StudyNode("../escape")],
                      [StudyNode("root"), StudyNode("copy", [replace("/title", "renamed")])]):
            with self.assertRaises(ValueError):
                StudyDAG("invalid", graph(), nodes).preflight()
        control = StudyNode("repeat", independent_label="independent")
        self.assertEqual(len(StudyDAG("control", graph(), [StudyNode("root"), control]).preflight()), 2)

    def test_failed_blocked_and_absent_nodes_stay_in_denominator(self):
        dag = StudyDAG("all", graph(), [StudyNode(str(i), [replace(SPEED, i+1.)]) for i in range(4)])
        rows = [dict(node_id=str(i), status=status) for i, status in enumerate(["completed", "failed", "blocked"])]
        result = summarize_study_dag(dag, rows)
        self.assertEqual(result["verdict"], Verdict.FAIL)
        self.assertEqual((result["total_nodes"], result["completed_nodes"],
                          result["failed_nodes"], result["pending_nodes"]), (4, 1, 1, 2))
        self.assertEqual(result["statuses"], {"0": "completed", "1": "failed", "2": "blocked", "3": "pending"})
        self.assertTrue(result["denominator_intact"])
        self.assertEqual(summarize_study_dag(dag, rows[2:])["verdict"], Verdict.BLOCKED)
        self.assertEqual(summarize_study_dag(dag, [])["verdict"], Verdict.UNKNOWN)
        done = [dict(node_id=str(i), status="completed") for i in range(4)]
        self.assertEqual(summarize_study_dag(dag, done)["verdict"], Verdict.EVIDENCE_COMPLETE)
        with self.assertRaises(ValueError):
            summarize_study_dag(dag, rows + done)
