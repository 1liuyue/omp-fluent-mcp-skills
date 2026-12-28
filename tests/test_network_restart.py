"""Same-pair transient preparation, timing and fail-closed publication."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from omp_platform.meshing.internal_flow import register_flow
from omp_platform.store import RunStore, sha256_file
from omp_platform.studies import network_restart as restart
from omp_platform.studies.workflow import _clock, _snapshot, canonical, digest
from omp_platform.studies.workflow_bundle import workflow


class WarmStart(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.destination = self.root/"trial"
        mesh = self.root/"test.msh"
        mesh.write_bytes(b"test mesh")
        controls = dict(density_kg_m3=998., viscosity_pa_s=.001, intensity=.05, viscosity_ratio=10.,
                        diameter_m=.04, residual_limit=.001, iterations=80, inlets={"feed": 1.},
                        outlets={"exit": 0.})
        budget = dict(max_cores=4,max_ram_gb=6.,min_free_disk_gb=.01,max_wall_seconds=900)
        parent = register_flow(self.root/"parent",mesh,controls,dict(cell_count=150),budget,[])
        self.source = Path(parent["run_dir"])
        anchor = _snapshot(self.source)
        self.steady = anchor["spec"]
        self.pair = {}
        for key,kind in (("", "cas"), ("data_","dat")):
            path = self.root/f"final.{kind}.h5"
            path.write_text(kind)
            self.pair[key] = path,sha256_file(path)
        self.row = dict(run_id=self.source.name,receipt_sha256="c"*64, snapshot_sha256=anchor["snapshot_file_sha256"],
                        stop="converged",blockers=[],outlet_backflow_kg_s={"exit":0.},
                        transition_review={"action":"retain_monitored_steady_result"},
                        cells=150,cas_sha256=self.pair[""][1], dat_sha256=self.pair["data_"][1])
        self.level = ((),dict(volume_m3=.01,port_areas={"feed":{"area_m2":.1}}))
        self.plan = dict(role="regression")
        self.parent = SimpleNamespace(clocks=[],plan=self.plan,steady=[self.source],levels=[self.level],
                                      sources=[self.source],recheck=lambda:None)
        self.index = self.root/"original.json"
        self.index.write_bytes(canonical(dict(role="regression",grids=[],time_steps=[])))
        self.raw = dict(version=1,campaign=dict(path=self.index.name,sha256=sha256_file(self.index)),
                        seed_run_id=self.source.name,receipt_sha256="c"*64,mode="converged",
                        clock=dict(time_step_s=.01,stride=2,burn_in_intervals=6,window_intervals=60,
                                   max_iter_per_step=45,mean_rel_tol=.02))
        self.request = self.root/"request.json"

    def prepare(self, *, pair=None, plan_pin=None, output=None):
        self.request.write_bytes(canonical(self.raw))
        with (patch.object(restart,"prepare",return_value=self.parent),
              patch.object(restart,"_observe",return_value=self.row),
              patch.object(restart,"_pair",return_value=pair or self.pair)):
            return workflow("restart", self.request, root=self.root, request_sha256=digest(self.raw),
                            plan_sha256=plan_pin or digest(self.plan), output=output or self.destination)

    def test_three_new_frozen_projects_share_initial_pair_and_physical_samples(self):
        result = self.prepare()
        self.assertEqual(result["status"],"prepared")
        self.assertTrue(result["clock"]["planned_five_blocks"])
        self.assertEqual(result["required_actions"],["solve","qualify"])
        index = self.destination/"campaign.json"
        self.assertEqual(sha256_file(index),result["campaign_sha256"])
        self.assertEqual(sha256_file(self.index),self.raw["campaign"]["sha256"])
        specs = []
        for i,rel in enumerate(json.loads(index.read_bytes())["time_steps"]):
            run = self.root/rel
            anchor = _snapshot(run)
            self.assertEqual(result["snapshots"][run.name],anchor["snapshot_file_sha256"])
            self.assertIsNone(RunStore(run).get_active_grant())
            self.assertIsNone(RunStore(run).get_kv("solve_job"))
            spec = anchor["spec"]
            specs.append(spec)
            stage, = spec["solution"]["stages"]
            self.assertEqual(stage["num_time_steps"],132 * 2**i)
            self.assertEqual(stage["time_step_s"],.01 / 2**i)
            self.assertEqual(stage["transient_monitor"]["batch_time_steps"],2 * 2**i)
            self.assertEqual(stage["transient_monitor"]["min_samples"],61)
            self.assertEqual(spec["resource_limits"],self.steady["resource_limits"])
            for key,(_,pin) in self.pair.items():
                self.assertEqual(sha256_file(run.parent.parent/spec["source"][key+"rel_path"]),pin)
        self.assertEqual(len(specs),3)
        self.assertEqual(_clock(specs,self.steady),result["initial"])
        for kind in (".cas.h5",".dat.h5"):
            def rehash(p):
                return "f"*64 if str(p).endswith(kind) else sha256_file(p)
            with patch("omp_platform.studies.workflow.sha256_file",side_effect=rehash), \
                 self.assertRaisesRegex(ValueError,"initial_field_changed"):
                _snapshot(run)
        with self.assertRaisesRegex(ValueError,"isolated"):
            self.prepare()


    def test_core_reduction_preserves_clock_pair_and_other_budgets_across_all_levels(self):
        initial = self.prepare()
        first = self.destination
        self.destination = self.root/"smaller"
        self.raw["max_cores"] = 2
        reduced = self.prepare()
        self.assertEqual(initial["seed_max_cores"], 4)
        self.assertEqual(initial["seed_max_cores"], reduced["seed_max_cores"])
        self.assertEqual(initial["clock"], reduced["clock"])
        self.assertEqual(initial["initial"], reduced["initial"])
        self.assertNotEqual(initial["request_sha256"], reduced["request_sha256"])
        self.assertEqual(reduced["transient_limits"], dict(self.steady["resource_limits"], max_cores=2))
        def levels(folder):
            return [_snapshot(self.root/name) for name in json.loads((folder/"campaign.json").read_bytes())["time_steps"]]
        for a, b in zip(levels(first), levels(self.destination), strict=True):
            self.assertEqual(a["spec"]["resource_limits"]["max_cores"], 4)
            self.assertEqual(b["spec"], dict(a["spec"], resource_limits=reduced["transient_limits"]))
            self.assertNotEqual(a["snapshot_file_sha256"], b["snapshot_file_sha256"])
        self.assertEqual(_snapshot(self.source)["spec"], self.steady)

    def test_restart_budget_cannot_relax_the_source_limits(self):
        for changes in (dict(max_cores=True), dict(max_cores=2.5), dict(max_cores=0),
                        dict(max_cores=5), dict(max_ram_gb=8), dict(max_wall_seconds=3600)):
            self.raw.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.prepare()
            self.assertFalse(self.destination.exists())
            for k in changes:
                del self.raw[k]

    def test_unexpected_resource_change_does_not_publish_the_new_index(self):
        freeze = restart._freeze
        def altered(*args):
            run, anchor = freeze(*args)
            anchor["spec"]["resource_limits"]["max_ram_gb"] += 1
            return run, anchor
        with patch.object(restart, "_freeze", side_effect=altered), self.assertRaisesRegex(ValueError, "limits_changed"):
            self.prepare()
        self.assertFalse((self.destination/"campaign.json").exists())

    def test_seed_rejection_and_explicit_diagnostic_class(self):
        self.row.update(stop="iteration_limit",blockers=["steady_iteration_limit"])
        with self.assertRaisesRegex(ValueError,"not_converged"):
            self.prepare()
        self.raw["mode"] = "diagnostic"
        for issue in ("wall_resolution","flow_warnings","mass_imbalance"):
            self.row["blockers"] = ["steady_iteration_limit",issue]
            with self.assertRaisesRegex(ValueError,"unsafe_diagnostic"):
                self.prepare()
        self.row["blockers"] = ["steady_iteration_limit"]
        self.plan["role"] = "delivery"
        with self.assertRaisesRegex(ValueError,"unsafe_diagnostic"):
            self.prepare()
        self.plan["role"] = "development"
        self.assertEqual(self.prepare()["mode"],"diagnostic")

    def test_only_one_resolved_initial_reversal_is_diagnostic(self):
        self.raw["mode"] = "startup_reversal"
        cfg = restart.Restart.model_validate(self.raw)
        warning = dict(reversed_flow={"count":1})
        first = dict(pathology=warning,last={"iter":10})
        later = dict(pathology={},window_reset=False)
        stage = dict(pathology=[warning],batches=[first,later])
        windows = [dict(start=start,warnings={},mass_failure_batches=0,signals=[]) for start in (20,130)]
        self.row.update(blockers=["flow_warnings"],long_window_review=dict(windows=windows))
        selected = restart._select([self.row],cfg,"regression")
        restart._check_history(stage,selected)
        for history in (dict(stage,batches=[first,dict(later,pathology=warning)]),
                        dict(stage,batches=[first,dict(later,window_reset=True)]),
                        dict(stage,pathology=[{"divergence":{}}])):
            with self.assertRaisesRegex(ValueError,"unresolved_startup"):
                restart._check_history(history,selected)
        windows[-1]["mass_failure_batches"] = 1
        with self.assertRaisesRegex(ValueError,"unresolved_startup"):
            restart._check_history(stage,selected)
        self.row["outlet_backflow_kg_s"]["exit"] = 1.e-10
        with self.assertRaisesRegex(ValueError,"backflow"):
            restart._select([self.row],cfg,"regression")

    def test_registration_change_leaves_no_campaign(self):
        self.pair["data_"][0].write_text("changed field")
        with self.assertRaisesRegex(ValueError,"changed_during_restart"):
            self.prepare()
        self.assertFalse((self.destination/"campaign.json").exists())

    def test_changed_source_and_plan_rejected_before_output(self):
        with self.assertRaisesRegex(ValueError,"steady_plan"):
            self.prepare(plan_pin="d"*64)
        with self.assertRaisesRegex(ValueError,"isolated"):
            self.prepare(output=self.source.parent.parent/"proposed")
        self.raw["receipt_sha256"] = "e"*64
        with self.assertRaisesRegex(ValueError,"receipt_changed"):
            self.prepare()
        self.index.write_text("{}")
        with self.assertRaisesRegex(ValueError,"source_changed"):
            self.prepare()
        self.assertFalse(self.destination.exists())

    def test_disk_reserve_accounts_for_three_independent_copies(self):
        with patch.object(restart.shutil,"disk_usage",return_value=SimpleNamespace(free=10_000_006)):
            with self.assertRaisesRegex(ValueError,"storage"):
                self.prepare()
        self.assertFalse(self.destination.exists())

    def test_clock_rejects_insufficient_duration_and_unsupported_fields(self):
        clock = self.raw["clock"]
        for invalid in (dict(stride=True),dict(stride=0),dict(window_intervals=6),
                        dict(burn_in_intervals=2),dict(window_intervals=8),dict(mean_rel_tol=.021),
                        dict(time_step_s=1.e-323),dict(time_step_s=1.e308),dict(pseudo_time_method="off")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                restart._stages(restart.Clock.model_validate(clock|invalid),self.steady,self.level[1])
        altered = deepcopy(self.steady)
        altered["solution"]["stages"][0]["relaxation"] = {"pressure":.7}
        with self.assertRaisesRegex(ValueError,"unsupported_steady"):
            restart._stages(restart.Clock.model_validate(clock),altered,self.level[1])
