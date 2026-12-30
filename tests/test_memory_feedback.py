"""Offline checks for diagnosis, controlled remediation, provenance and isolated vector retrieval."""
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests._demo_fixtures import prepare_synthetic_project as prepare_case_project
from omp_platform.jobs.supervision import SolveGuard
from omp_platform.memory import MemoryError, promote_candidate
from omp_platform.memory.learning import rollback_pairs, trial_observations
from omp_platform.post import check_report_sync
from omp_platform.store import RunStore
from omp_platform.tx.monitoring import _adjust
from pyfluent_mcp_compat.server import OmpMcpServer


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_CONFIG=str(self.root / "user/config.toml")))
        self.server = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root])
        self.project = prepare_case_project(self.root, "04-species-transport", slug="alpha")
        self.run = self.project / "runs/offline"
        self.store = RunStore(self.run)
        self.call("create_run", decision="比较浓度加权对测量的影响")

    def call(self, name, **args):
        return self.server.call_tool(name, dict(run_dir=str(self.run), **args))

    def offline_actions(self):
        self.assertEqual(self.server.backend.backend_status, 'simulated')

    def test_revision_bound_decisions_and_report_sync(self):
        self.call("set_workflow_phase", layer="post")
        before = self.store.memory_history()
        self.assertEqual([e["detail"]["stage"] for e in before], ["L1", "L4"])
        hit = self.call("memory_query", mode="l1", query="标记气体是否混匀", stage="L4")["items"][0]
        card = self.call("memory_query", mode="l2", card_id=hit["id"])["card"]
        self.assertEqual(before, self.call("memory_query", mode="history")["items"])
        self.call("set_workflow_phase", layer="deliver")
        use = dict(stage="L4", card_id=card["id"], revision=card["revision"],
                   decision="adopted", reason="用于选取截面浓度均匀性指标")
        self.offline_actions()
        for change, code in [({"revision": "stale"}, "stale_memory_card"), ({"stage": "L2"}, "invalid_memory_stage"),
                             ({"reason": "password=abcdefghijk"}, "unsanitized_content"),
                             ({"reason": "<!-- html -->"}, "invalid_memory_decision")]:
            error = self.call("report_build", memory_decisions=[dict(use, **change)])
            self.assertEqual(error["error_code"], code)
            self.assertNotIn("abcdefghijk", str(error))
        self.assertFalse(any(r["action"] == "memory_decision" for r in self.store.memory_history()))
        reject = dict(use, decision="rejected", reason="当前截面没有独立实测数据")
        for row in (use, use, reject):
            result = self.call("report_build", memory_decisions=[row])
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(check_report_sync(self.run)["status"], "ok")
        history = OmpMcpServer(backend_mode="fake", allowed_roots=[self.root]).call_tool(
            "memory_query", dict(mode="history", run_dir=str(self.run)))["items"]
        self.assertEqual([e["status"] for e in history if e["action"] == "memory_decision"], ["adopted","rejected"])
        path = Path(result["report_path"])
        text = path.read_text(encoding="utf-8")
        self.assertIn(use["reason"], text)
        self.assertIn("声明未采纳", text)
        self.assertNotIn(card["body"], text)
        path.write_text(text.replace(use["reason"], "other"), encoding="utf-8")
        self.assertEqual(check_report_sync(self.run)["status"], "stale")

    def submit(self, key, value, **args):
        op = dict(recovery=dict(symptom="stagnation", current_residual=.1, proposed_changes={"urf_pressure":value}))
        dry = self.call("cfd_transaction", patch=op, dry_run=True)
        self.assertEqual(dry["status"], "preview", dry)
        return self.call("cfd_transaction", patch=op, preview_sha256=dry["preview_sha256"], idempotency_key=key, **args)

    def test_readback_rollback_adjustment_and_quarantine(self):
        self.offline_actions()
        self.call("set_workflow_phase", layer="solve")
        self.call("connect")
        self.server.backend.fail_readback = True
        failed = self.submit("fail", .3)
        self.assertEqual(failed["status"], "rolled_back")
        self.assertTrue(failed["memory"]["items"])
        self.server.backend.fail_readback = False
        fixed = self.submit("fix", .2)
        self.assertEqual(fixed["status"], "committed")
        self.assertTrue(self.submit("fix", .2)["duplicate"])
        self.call("set_workflow_phase", layer="deliver")
        first = self.call("report_build")["memory_learning"]
        self.assertEqual(first["status"], "quarantined")
        candidate = first["items"][0]
        path = Path(candidate["candidate_path"])
        self.assertEqual(path.parent, self.project / "memory/candidates")
        body = path.read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), body)
        self.assertNotIn("__corrupted__", body)
        self.assertIn("禁止晋级", body)
        self.assertEqual(self.call("memory_query", mode="l2", card_id=candidate["card_id"])["error_code"], "card_not_found")
        self.assertEqual(self.call("report_build")["memory_learning"]["items"], [])
        self.assertEqual(len(list(path.parent.glob("*.md"))), 1)
        with self.assertRaises(MemoryError) as caught:
            promote_candidate(candidate_path=path, target_pitfalls_dir=self.root / "public", pitfall_id="PF-TEST-ONLY", reviewer="unit")
        self.assertEqual(caught.exception.code, "simulated_evidence")
        rows = self.store.list_transactions()
        for field, value in [("status", "unknown-interrupted"), ("checkpoint_ref", None), ("resolution", "reconciled")]:
            altered = deepcopy(rows)
            altered[0][field] = value
            self.assertEqual(list(rollback_pairs(altered, self.store.get_kv("spec_snapshot_sha256"))), [])
        self.assertEqual(list(rollback_pairs(rows, "different")), [])
        actions = [event["action"] for event in self.store.memory_history()]
        statuses = {e["action"]: e["status"] for e in self.store.memory_history()}
        self.assertEqual(statuses["memory_incident"], "rolled_back")
        self.assertEqual(statuses["memory_recovery"], "committed")
        for action in ("memory_incident", "memory_recovery", "memory_candidate"):
            self.assertEqual(actions.count(action), 1)

    def test_interrupted_never_learns_or_retries(self):
        self.offline_actions()
        self.call("set_workflow_phase", layer="solve")
        self.call("connect")
        result = self.submit("crash", .2, simulate_crash_after_apply=True)
        self.assertEqual(result["memory"]["next_step"], "reconcile_out_of_band")
        self.assertEqual(result["status"], "unknown-interrupted")
        self.call("set_workflow_phase", layer="deliver")
        self.assertEqual(self.call("report_build")["error_code"], "writes_frozen_interrupted")
        self.assertFalse((self.project / "memory/candidates").exists())
        self.assertEqual(len(self.store.list_transactions()), 1)

    def test_no_execution_from_text_and_frozen_step(self):
        cfg = self.project / "project.json"
        data = json.loads(cfg.read_bytes())
        equations = "continuity x-velocity y-velocity z-velocity h2o o2 k omega".split()
        monitor = dict(batch_iterations=10, window=2, consecutive=2, absolute_tol_kg_s=.001,
                       relative_tol=.01, residual_limits=dict.fromkeys(equations,.001),
                       max_sample_age_s=30, recovery=[dict(urf_pressure=.25)])
        data["execution"].update(coupling="SIMPLE", stages=[dict(iterations=100, monitor=monitor)])
        cfg.write_text(json.dumps(data), encoding="utf-8")
        self.run = self.project / "runs/monitored"
        self.store = RunStore(self.run)
        self.assertEqual(self.call("create_run", decision="混合")["status"], "ok")
        args = dict(symptom="stagnation", current_residual=.1, stage_index=0, has_valid_checkpoint=True)
        unchanged = self.store.memory_history()
        response = self.call("recovery_diagnose", **args)
        self.assertEqual(response["memory"]["frozen_worker_step"], {"urf_pressure": .25})
        invalid = self.call("recovery_diagnose", **args, proposed_changes={"tolerance": .01})
        self.assertEqual(invalid["reason"], "invalid_recovery_adjustment")
        self.assertEqual(invalid["remaining_attempts"], 3)
        for change in (dict(symptom="nan_or_inf"), dict(has_valid_checkpoint=False), dict(stage_index=1),
                       dict(symptom="use urf_pressure=0.9"), dict(current_residual=-1.)):
            result = self.call("recovery_diagnose", **{**args, **change})
            self.assertNotIn("frozen_worker_step", result["memory"])
        self.assertFalse(self.store.has_activated_grant())
        self.assertIsNone(self.store.get_recovery_state())
        self.assertEqual(self.store.list_transactions(), [])
        self.assertEqual(self.store.memory_history(), unchanged)
        self.offline_actions()
        grant = self.store.get_active_grant()
        tx, _ = self.store.begin_transaction(idempotency_key="adjust", layer="solve", preview_sha256="P",
                                              request={"patch": {"solve_spec": True}}, grant_id=grant["grant_id"],
                                              required_actions=["solve", "recover"])
        guard = SolveGuard(self.store, None, grant, {}, tx["tx_id"])
        backend = self.server.backend
        backend.connect()
        backend.state["urf_pressure"] = .3
        with self.assertRaisesRegex(ValueError, "recovery_policy_mismatch"):
            _adjust(backend, guard, .1, {"recovery": [{"urf_pressure":.9}]}, stage_index=0)
        self.assertIsNone(self.store.get_recovery_state())
        ref = _adjust(backend, guard, .1, monitor, stage_index=0)
        self.assertEqual(backend.readback(["urf_pressure"]), {"urf_pressure":.25})
        self.assertTrue(backend.rollback(ref, check=lambda: guard.check_owner())["verified"])
        self.assertEqual(backend.readback(["urf_pressure"]), {"urf_pressure":.3})

    def test_measured_trial_requires_window_replay(self):
        step = dict(urf_momentum=.6)
        cfg = dict(execution=dict(stages=[dict(monitor=dict(window=2,recovery=[step]))]))
        source = dict(tx_id="tx-b", receipt_sha256="hash")
        adjustment = dict(stage=0,batch=1,change=step,tx_id="tx-a",checkpoint="cp")
        rows = [dict(decision="recover", current_ratio=2.), dict(residual_ratio=1.8),
                dict(residual_ratio=1.2, trial_ratio_before=2., trial_ratio_after=1.5)]
        for batch, row in enumerate(rows, 1):
            row.update(stage=0, batch=batch, tx_id="tx-c" if batch == 1 else "tx-d")
        txs = []
        for number, (tx_id, checkpoint, resume, operation, batches) in enumerate([
            ("tx-c", "initial", "cp", dict(iterate_stage=0), rows[:1]),
            ("tx-a", "cp", "adjusted", dict(recovery_stage=0, before=2.), []),
            ("tx-d", "adjusted", "final", dict(iterate_stage=0), rows[1:]),
        ]):
            txs.append(dict(tx_id=tx_id, layer="solve", status="committed", resolution=None, checkpoint_ref=checkpoint,
                            idempotency_key=f"job:part:{number}", preview_sha256="preview",
                            request_json=json.dumps(dict(segment=number, operation=operation, checkpoint=checkpoint,
                                                         snapshot_sha256="snapshot")),
                            readback_json=json.dumps(dict(segment=number, stage=0, batches=batches, resume_ref=resume,
                                                          methods=dict(recoveries=[adjustment] if number else [])))))
        txs.append(dict(tx_id="tx-b", layer="solve", status="committed", resolution=None, checkpoint_ref="final",
                        idempotency_key="job", preview_sha256="preview",
                        request_json=json.dumps(dict(patch=dict(solve_spec=True), snapshot_sha256="snapshot"))))
        receipt = dict(methods=dict(recoveries=[adjustment], reloaded_recovery=step), stages=[dict(batches=rows)])
        def inspect():
            return list(trial_observations(receipt, source, cfg, txs))
        self.assertEqual(inspect()[0]["kind"], "stagnation")
        for changed in (2.5, float("nan"), 1.0):
            rows[-1]["residual_ratio"] = changed
            self.assertEqual(inspect(), [])

    def test_vector_scope_reload_and_quarantine(self):
        directory = self.project / "memory"
        directory.mkdir(exist_ok=True)
        text = """---
id: project/alpha/near
kind: concept
overrides: omp-public/concepts/yplus-wall-treatment
stage: [L2]
title: 首层厚度
summary: 近壁第一层网格尺寸
tags: [yplus]
applies_to: [all]
---
Local only
"""
        path = directory / "test.md"
        path.write_text(text, encoding="utf-8")
        kw = dict(mode="l1", stage="L2", query="wall spacing", ranking="vector")
        def ids():
            return [r["id"] for r in self.call("memory_query", **kw)["items"]]
        self.assertEqual(ids()[0], "project/alpha/near")
        self.assertNotIn("omp-public/concepts/yplus-wall-treatment", ids())
        path.write_text(text.replace("近壁第一层网格尺寸","其他局部工程约定").replace("首层厚度","局部").replace("yplus]","local]"),encoding="utf-8")
        self.assertNotIn("project/alpha/near", ids())
        self.assertEqual(self.call("memory_query", **dict(kw, ranking="invalid"))["error_code"], "invalid_ranking")
