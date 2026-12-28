"""Workflow-level contracts for lineage, independent references and artifact integrity."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from omp_platform.eval.holdout import Plan
from omp_platform.post.workflow_review import summarize, worst, plot_rows
from omp_platform.studies.workflow import _clock, _invariants, _prompt, canonical, digest, match_seed, prepare
from omp_platform.studies.workflow_bundle import _destination, _files, _verify, workflow
from omp_platform.studies.workflow_trial import Trial, bind_trial, experiment


def restart(index):
    return dict(source=dict(kind="case_data",dimension=3,coord_unit="m",sha256="a"*64,
                            data_sha256="b"*64,cell_count=123,allowed_transitions=["steady_to_transient"]),
                resource_limits=dict(max_cores=4),
                regime=dict(compressible=False),physics=dict(energy=False,time_mode="transient",
                turbulence="sst-k-omega",transient_formulation="second-order-implicit"),
                fluid=dict(density=1.), boundaries=dict(p=dict(kind="pressure-outlet")),
                solution=dict(initialization="resume",stages=[dict(time_step_s=.025/2**index,
                    num_time_steps=30*2**index,discretization={},equations=["continuity"],
                    transient_monitor=dict(mean_rel_tol=.02, mean_abs_tol=0.,batch_time_steps=2**index,
                                           port_statistics="flow-and-pressure"))]))


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def save(self, name, data):
        p = self.root/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(canonical(data))
        return p,digest(data)


class CampaignTests(Workspace):
    def test_steady_transition_excludes_only_expected_changes(self):
        levels = [restart(i) for i in range(3)]
        steady = restart(0)
        steady["physics"].update(time_mode="steady")
        steady["solution"]["initialization"] = "hybrid"
        self.assertEqual(_invariants(steady),_invariants(levels[0]))
        self.assertEqual(_clock(levels,steady),dict(cells=123,cas_sha256="a"*64,dat_sha256="b"*64))
        self.assertIsNone(_clock([],steady))
        for edit in (lambda x:x["fluid"].update(density=2.),
                     lambda x:x["boundaries"]["p"].update(kind="pressure-inlet"),
                     lambda x:x["physics"].update(turbulence="other"),
                     lambda x:x["solution"]["stages"][0].update(equations=[]),
                     lambda x:x["solution"]["stages"][0].update(num_time_steps=30),
                     lambda x:x["solution"]["stages"][0].update(batch_time_steps=2),
                     lambda x:x["solution"]["stages"][0]["transient_monitor"].update(batch_time_steps=1),
                     lambda x:x["source"].update(allowed_transitions=[]),
                     lambda x:x["source"].update(coord_unit="mm"),
                     lambda x:x["source"].update(data_sha256="d"*64)):
            bad = deepcopy(levels)
            edit(bad[-1])
            with self.assertRaises(ValueError):
                _clock(bad,steady)
        for spec in levels:
            spec["solution"]["stages"][0]["transient_monitor"]["mean_rel_tol"] = .03
        with self.assertRaisesRegex(ValueError,"time_levels"):
            _clock(levels,steady)

    def test_time_levels_may_share_a_lower_core_limit_but_cannot_mix_partitions(self):
        steady = restart(0)
        levels = [restart(i) for i in range(3)]
        for level in levels:
            level["resource_limits"]["max_cores"] = 3
        self.assertEqual(_clock(levels, steady)["cells"], 123)
        for limits in ({}, {"max_cores": 4}, {"max_cores": 3.0}, {"max_cores": True}, None):
            bad = deepcopy(levels)
            bad[1]["resource_limits"] = limits
            with self.subTest(limits=limits), self.assertRaisesRegex(ValueError, "shared_transient_core"):
                _clock(bad, steady)
        with self.assertRaisesRegex(ValueError, "shared_transient_core"):
            _clock([dict(s, resource_limits={}) for s in levels], steady)

    def test_both_fields_and_count_must_match_one_seed(self):
        seed = _clock([restart(0)],restart(0))
        good = dict(seed,run_id="coarse")
        self.assertEqual(match_seed(seed,[good]),"coarse")
        for wrong in ([],[good,good],[dict(good,cas_sha256="c"*64)],[dict(good,dat_sha256="d"*64)],
                      [dict(good,cells=124)]):
            with self.assertRaisesRegex(ValueError,"ambiguous_steady_seed"):
                match_seed(seed,wrong)

    def test_prompt_in_immutable_manifest_and_contents_are_both_required(self):
        run = self.root/"runs"/"one"
        file = self.root/"inputs/prompts/task.md"
        file.parent.mkdir(parents=True)
        original = b"Check the pressure drop"
        file.write_bytes(original)
        pin = sha256(original).hexdigest()
        row = dict(category="prompts",rel_path="inputs/prompts/task.md",sha256=pin)
        def register(rows):
            self.save("inputs/input_manifest.json",dict(entries=rows))
        for bad in ([],[row,row],[dict(row,category="reference")]):
            register(bad)
            with self.assertRaisesRegex(ValueError,"frozen_prompt"):
                _prompt(run,pin)
        register([row])
        _prompt(run,pin)
        file.write_bytes(b" ")
        with self.assertRaisesRegex(ValueError,"changed_or_empty"):
            _prompt(run,pin)

    def test_blind_requires_registry_before_opening_run_and_no_path_discovery(self):
        raw = dict(role="blind",version=1,prompt_sha256="f"*64,time_steps=[],
                   grids=[dict(mesh="../missing",native="q",steady="s")]*3)
        path,pin = self.save("campaign.json",raw)
        with self.assertRaisesRegex(ValueError,"blind_workflow"):
            prepare(self.root,path,pin)
        path,pin = self.save("campaign.json",dict(raw,role="regression"))
        with self.assertRaisesRegex(ValueError,"relative_campaign"):
            prepare(self.root,path,pin)
        with self.assertRaisesRegex(ValueError,"commitment_mismatch"):
            prepare(self.root,path,"e"*64)
        with self.assertRaisesRegex(ValueError,"external_commitments"):
            workflow("replay",path,root=self.root,request_sha256=pin,output=self.root/"new")
        self.assertFalse((self.root/"new").exists())

    def test_cli_requires_explicit_review_for_numeric_or_experimental_acceptance(self):
        from omp_fluent_mcp.cli_parser import build_parser
        from omp_fluent_mcp.cli_handlers import dispatch_extended_command
        from unittest.mock import patch
        for mode in ("--require-numerical","--require-experiment"):
            for action in ("plan","steady","verify-steady","verify"):
                args = build_parser().parse_args(["workflow",action,"index.json","--root",str(self.root),
                                                   "--request-sha256","e"*64,mode])
                output = []
                with patch("omp_platform.studies.workflow_bundle.workflow") as runner:
                    runner.return_value = dict(status="verified",experiment="not_registered",
                                               summary=dict(numerical_evidence_complete=False))
                    rc = dispatch_extended_command(args,output.append)
                    self.assertEqual(rc,2)
                    if action != "verify":
                        runner.assert_not_called()
                        self.assertEqual(output[0]["reason"],"cannot_score_a_plan")
                    else:
                        self.assertIs(output[0]["requirements_met"],False)

    def test_review_cannot_target_source_project_or_reuse_an_existing_directory(self):
        project = self.root/"one"
        project.mkdir()
        dest = self.root/"review"
        self.assertEqual(_destination(self.root,dest,{project},verify=False),dest)
        dest.mkdir()
        for path in (dest,project/"other",self.root/"INPUTS",self.root/"runs",self.root.parent/"escape"):
            with self.assertRaises(ValueError):
                _destination(self.root,path,{project},verify=False)

    def test_csv_recomputes_only_active_times_including_per_sample_split(self):
        from omp_platform.post.transient_flow import _sample_stats
        from omp_platform.studies.workflow_bundle import _write_windows
        from tests.test_transient_port_study import history
        _,cfg,stage,zones = history()
        cfg["transient_monitor"]["burn_in_time_s"] = .3
        batches = stage["batches"]
        base = _sample_stats(stage,cfg,zones)
        self.assertNotIn("window_samples",base)
        stats = _sample_stats(stage,cfg,zones,include_window=True)
        samples = stats["window_samples"]
        self.assertEqual(len(samples),8)
        self.assertEqual(samples[0]["time_s"],.3)
        self.assertAlmostEqual(samples[0]["metrics"]["split:down"],1/3)
        self.assertNotIn("split:down",batches[-1]["metrics"])
        stats["samples_s"] = [row["flow_time_s"] for row in batches]
        clock = dict(levels=[stats],relative_tolerance=cfg["transient_monitor"]["mean_rel_tol"])
        _write_windows(self.root,clock)
        samples[0]["metrics"]["split:down"] = .2
        bad = self.root/"bad"
        bad.mkdir()
        with self.assertRaisesRegex(ValueError,"exported_statistics_changed"):
            _write_windows(bad,clock)

    def test_bundle_pin_covers_all_artifacts_including_csv_and_caption(self):
        out = self.root/"out"
        f,_ = self.save("out/figures/trace.csv",[1,2])
        self.save("out/review.md",["text"])
        record = dict(scope="offline_numerical_review",plan_sha256="a"*64,files=_files(out))
        _,pin = self.save("out/manifest.json",record)
        self.assertEqual(_verify(out,pin,"a"*64),record)
        self.assertRaises(ValueError,_verify,out,pin,"f"*64)
        f.write_bytes(b"new")
        self.assertRaises(ValueError,_verify,out,pin,"a"*64)
        _,_ = self.save("out/manifest.json",dict(record,files=_files(out)))
        self.assertRaises(ValueError,_verify,out,pin,"a"*64)


class WorkflowMetrics(unittest.TestCase):
    def test_maxima_do_not_drop_unresolved_denominators(self):
        pair = dict(differences={"a":{"rms_relative":.2},"b":{"rms_relative":None}},runs=["1","2"])
        data = dict(comparisons=[pair])
        self.assertEqual(worst(data,["a","b"],"rms_relative"),dict(change=None,unresolved=["b"]))
        self.assertEqual(worst(data,["a"],"rms_relative")["change"],.2)
        pair["differences"]["a"]["rms_relative"] = float("nan")
        with self.assertRaisesRegex(ValueError,"invalid_response"):
            worst(data,["a"],"rms_relative")

    def test_only_selected_registered_response_is_scaled_for_figures(self):
        profile = {"split":dict(response="split:p",change=.2),"mass_flow_kg_s":dict(response="mass_flow_kg_s:p",change=.1)}
        sample = dict(blocks=[dict(start_s=i,end_s=i+1,rms=.0001) for i in range(5)])
        clock = dict(levels=[dict(time_step_s=.001/2**i,sampling={k+":p":sample for k in profile})
                             for i in range(3)])
        plan = dict(mesh_preflight=dict(levels=[dict(h_m=.001*i,volume_relative_error=.005*i) for i in (3,2,1)]))
        evidence = dict(transient=clock,summary=dict(rms_by_quantity=profile))
        volume,mass,split = list(plot_rows(plan,evidence))
        self.assertEqual(volume[3][0][2],[1.5,1.,.5])
        self.assertEqual((mass[2],mass[3][1][2]),("mg/s",[100.]*5))
        self.assertEqual((split[2],split[3][2][2]),("%",[.01]*5))
        self.assertEqual(sample["blocks"][0]["rms"],.0001)

    def test_successful_time_mean_does_not_override_grid_mass_or_rms(self):
        seed = dict(cas_sha256="a",dat_sha256="b",cells=10)
        planned = [dict(run_id=str(i),snapshot_sha256=str(i),limits=dict(max_cores=1)) for i in range(3)]
        plan = dict(restart=seed,role="regression",steady=planned,transient=planned)
        rows = [dict(row,requested_cores=1,stop="iteration_limit",relative_imbalance=.002,
                     cas_sha256="a",dat_sha256="b",cells=10+i,
                     sampling={"split:p":dict(blockers=["insufficient"],mean_resolved=True,rms_resolved=False)})
                for i,row in enumerate(planned)]
        q = dict(verdict="UNKNOWN",medium_fine_change=.02)
        steady = dict(levels=rows,quantities={"split:p":q},grid_independence="UNKNOWN")
        clock = dict(levels=rows,source_sha256="a",data_sha256="b",rms_responses=["split:p"],
                     comparisons=[dict(runs=["0","1"],differences={"split:p":dict(mean=.001,rms_relative=.1)})],
                     verdict="EVIDENCE-COMPLETE",rms_relative_verdict="UNKNOWN",rms_blockers=["rms"],
                     long_window_verdict="UNKNOWN")
        report = summarize(plan,steady,clock)
        self.assertFalse(report["numerical_evidence_complete"])
        self.assertEqual(report["gates"]["steady_mass"],"FAIL")
        self.assertEqual(report["physical_verdict"],"UNKNOWN")
        with self.assertRaisesRegex(ValueError,"different_transient"):
            summarize(plan,steady,dict(clock,data_sha256="wrong"))
        rows[-1]["snapshot_sha256"] = "changed"
        with self.assertRaisesRegex(ValueError,"changed_since_planning"):
            summarize(plan,steady,clock)


class IndependentExperiment(Workspace):
    def setUp(self):
        super().setUp()
        self.spec = dict(physical_sha256="a"*64,snapshot_file_sha256="b"*64,spec=dict(
            bindings={z:dict(zone=z) for z in ("in","p","q")},
            boundaries={z:dict(kind="velocity-inlet" if z=="in" else "pressure-outlet") for z in ("in","p","q")}))
        self.stations = ["c"*64,"d"*64]
        sig = digest(dict(method="time_mean_of_port_metric_v1",metric="split:p",
                          station_sha256s=self.stations,protocol_sha256="e"*64,snapshot_sha256="b"*64))
        common = dict(unit="1",station_sha256s=self.stations,definition_sha256=sig)
        target = dict(**common,quantity="split",absolute_tolerance=.01)
        reference = dict(problem_sha256="a"*64,observations=dict(split=dict(**common,value=.4,reported_absolute_error=.02)))
        self.release,h = self.save("reference.json",reference)
        registration = dict(source="lab",reference_sha256=h,targets=dict(split=target))
        case = dict(role="blind",problem_sha256="a"*64,family="duct",input_station_sha256s=[],
                    registration=registration)
        self.data = dict(min_cases=1,min_experiments=1,min_families=1,cases=dict(new=case),
                         sources=dict(lab=dict(gaps=[],protocol_sha256="e"*64,family="duct")))
        _,p = self.save("registered.json",self.data)
        self.trial = Trial(plan="registered.json",plan_sha256=p,case="new",
                           stations=dict(zip(("p","q"),self.stations)),responses=dict(split="split:p"))
        self.plan = dict(trial=bind_trial(self.trial,Plan.model_validate(self.data),self.spec,digest))
        self.evidence = dict(transient=dict(levels=[dict(receipt_sha256="f"*64,time_history_sha256="1"*64,
                                                  metrics={"split:p":dict(mean=.41)})]))

    def test_wrong_order_and_other_problem_cannot_be_evaluated(self):
        for change in (dict(problem_sha256="0"*64),dict(family="wrong")):
            data = deepcopy(self.data)
            data["cases"]["new"].update(change)
            with self.assertRaises(ValueError):
                bind_trial(self.trial,Plan.model_validate(data),self.spec,digest)
        self.trial.stations = dict(zip(("q","p"),self.stations))
        with self.assertRaisesRegex(ValueError,"incompatible_trial"):
            bind_trial(self.trial,Plan.model_validate(self.data),self.spec,digest)

    def test_first_ledger_must_match_our_time_mean_and_receipt_before_reference_access(self):
        result = experiment(self.plan,self.evidence,self.root,digest)
        self.assertEqual(result["status"],"sealed")
        prediction = result["prediction"]
        for edit in (dict(predictions=dict(split=.5)),dict(receipt_sha256="0"*64),dict(number=2)):
            file,h = self.save("ledger",dict(plan_sha256=self.trial.plan_sha256,attempts=[dict(prediction,**edit)]))
            with self.assertRaisesRegex(ValueError,"does_not_match_prediction"):
                experiment(self.plan,self.evidence,self.root,digest,ledger=file,ledger_pin=h,release=self.root/"absent")
        file,h = self.save("ledger",dict(plan_sha256=self.trial.plan_sha256,attempts=[prediction]))
        result = experiment(self.plan,self.evidence,self.root,digest,ledger=file,ledger_pin=h,release=self.release)
        self.assertTrue(result["compared"])
        self.assertAlmostEqual(result["score"]["points"]["split"]["absolute_error"],.01)

    def test_reference_for_nonblind_or_unpinned_ledger_refused_before_access(self):
        result = experiment(dict(trial=None),self.evidence,self.root,digest)
        self.assertFalse(result["compared"])
        for plan in (self.plan,dict(trial=None)):
            with self.assertRaises(ValueError):
                experiment(plan,self.evidence,self.root,digest,release=self.root/"absent")
