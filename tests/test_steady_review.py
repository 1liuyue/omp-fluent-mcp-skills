from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from omp_platform.post.steady_review import _columns, _log_label, markdown, replay_steady, responses
from omp_platform.studies.workflow import canonical, digest
from omp_platform.studies.workflow_bundle import _files, _verify, workflow


def observation(i):
    q = {"drop_pa:a:x":[-3.,-2.,-1.][i],"split:x":[.63,.62,.59][i],"split:y":[.37,.38,.41][i],
         "discharge_kg_s:x":[.8,.7,.6][i]}
    return dict(run_id=str(i),snapshot_sha256=str(i)*64,receipt_sha256="d"*64,requested_cores=4,
                stop="iteration_limit" if i != 1 else "converged",cells=100*3**i,
                y_plus=dict(p95=.6),terminal=q,blockers=["steady_iteration_limit"] if i != 1 else [],
                window=dict(ranges={k:.01 for k in q}),relative_imbalance=.0001,
                iterations=100,reversal_warnings=0,transition_review=dict(action="review"))


class SteadyReview(TestCase):
    def setUp(self):
        self.rows = [observation(i) for i in range(3)]
        frozen = [dict(run_id=r["run_id"],snapshot_sha256=r["snapshot_sha256"],limits=dict(max_cores=4))
                  for r in self.rows]
        plan = dict(role="regression",trial=None,mesh_preflight=dict(ratios=[1.35,1.35]),steady=frozen,
                    geometry=dict(step_sha256="a"*64))
        self.prepared = SimpleNamespace(plan=plan,clocks=[],steady=[1,2,3],levels=[1,2,3])

    def replay(self):
        with patch("omp_platform.post.steady_review._observe",side_effect=self.rows):
            return replay_steady(self.prepared)

    def test_unconverged_endpoints_cannot_qualify_or_supply_missing_time_data(self):
        result = self.replay()
        stats = result["summary"]
        self.assertEqual((stats["monitored_stops"],stats["qualified_quantities"]),(1,0))
        self.assertEqual((stats["grid"],stats["time"],stats["physical_verdict"]),("UNKNOWN",)*3)
        self.assertEqual(stats["experiment"],"not_compared")
        self.assertFalse(result["transient"]["levels"])
        for item in result["steady"]["quantities"].values():
            self.assertIn("steady_iteration_limit",item["blockers"])
            self.assertIsNone(item["gci"])
        report = markdown(self.prepared.plan,result,dict(figures=[]))
        self.assertIn("iteration_limit",report)
        self.assertIn("未定",report)

    def test_mass_ticks_have_one_format_and_never_round_visible_positive_values_to_zero(self):
        ticks = [.1,.01,.001,.0001,.00001]
        self.assertEqual([_log_label(x,1.e-5) for x in ticks],["0.1","0.01","0.001","0.0001","0.00001"])
        for tick in [*ticks,1.e-9]:
            self.assertIn("e",_log_label(tick,1.e-9))
            self.assertEqual(float(_log_label(tick,1.e-9)),tick)

    def test_selection_preserves_signed_values_and_rejects_missing_changes(self):
        steady = self.replay()["steady"]
        self.assertEqual(responses(steady)["split"],"split:y")
        columns = {r[0]:r for r in _columns(steady)}
        self.assertEqual(columns["pressure"][4],[-3.,-2.,-1.])
        self.assertEqual(columns["split"][4],[37.,38.,41.])
        self.assertEqual(columns["mass"][4],[.01]*3)
        steady["quantities"]["split:y"]["medium_fine_change"] = None
        self.assertEqual(responses(steady)["split"],"split:x")
        steady["quantities"]["split:x"]["medium_fine_change"] = float("nan")
        with self.assertRaisesRegex(ValueError,"invalid_terminal"):
            responses(steady)

    def test_drift_or_mixed_campaign_is_rejected(self):
        review = self.replay()["steady"]
        review["levels"][0]["terminal"]["split:y"] = 1.
        with self.assertRaisesRegex(ValueError,"terminal_values"):
            list(_columns(review))
        self.rows[0]["snapshot_sha256"] = "f"*64
        with self.assertRaisesRegex(ValueError,"solution_changed"):
            self.replay()
        self.prepared.clocks = [1,2,3]
        with self.assertRaisesRegex(ValueError,"steady_only"):
            self.replay()

    def test_no_release_or_cross_scope_verification(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError,"no_experimental"):
                workflow("steady",root/"index",root=root,request_sha256="f"*64,release=root/"unopened")
            with self.assertRaisesRegex(ValueError,"external_commitments"):
                workflow("verify-steady",root/"index",root=root,request_sha256="f"*64,output=root,
                         plan_sha256="a"*64)
            (root/"figures").mkdir()
            manifest = dict(scope="steady_network_review",plan_sha256="a"*64,files=_files(root))
            (root/"manifest.json").write_bytes(canonical(manifest))
            self.assertEqual(_verify(root,digest(manifest),"a"*64,steady=True),manifest)
            with self.assertRaisesRegex(ValueError,"artifacts_changed"):
                _verify(root,digest(manifest),"a"*64)
            (root/"figures"/"data.csv").write_text("changed")
            with self.assertRaisesRegex(ValueError,"artifacts_changed"):
                _verify(root,digest(manifest),"a"*64,steady=True)
