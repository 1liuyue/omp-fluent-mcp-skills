"""Unit and in-process HTTP handler tests for the Fluent simulation lifecycle dashboard."""
from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "scripts", ROOT / "packages" / "omp-fluent-mcp" / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import sim_dashboard_server as srv
from omp_platform.human_summary import render_human_summary
from omp_platform.run_index import rebuild_run_index


class _DummyHandler:
    """Invoke DashboardHandler.do_GET in-process without binding a TCP socket."""

    @staticmethod
    def dispatch(handler_cls, path: str) -> tuple[int, dict[str, str], bytes]:
        obj = object.__new__(handler_cls)
        obj.path = path
        obj.wfile = io.BytesIO()
        status_holder = {"code": 200}
        headers: dict[str, str] = {}

        def send_response(code, message=None):
            status_holder["code"] = int(code)

        def send_header(k, v):
            headers[k] = v

        def end_headers():
            return None

        obj.send_response = send_response
        obj.send_header = send_header
        obj.end_headers = end_headers
        obj.do_GET()
        return status_holder["code"], headers, obj.wfile.getvalue()


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _make_new_layout_run(
    base: Path,
    project: str,
    run_name: str,
    *,
    gates: list[dict[str, object]] | None = None,
    declared: list[str] | None = None,
    current_version: str = "v2",
    events: str | None = None,
) -> Path:
    run_dir = (
        base / "runs" / run_name
        if project == srv.ROOT_PROJECT
        else base / "projects" / project / "runs" / run_name
    )
    evidence = run_dir / ".evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    _write_json(
        evidence / "run.json",
        {
            "schema_version": 4,
            "run_id": run_name,
            "created_utc": "2026-12-13T05:20:00Z",
            "mode": "resume",
            "objective": {"decision": f"parity evidence for {run_name}", "deliverables": []},
            "authorization": {
                "mutations": ["append evidence files"],
                "session_ownership": "owned",
                "exit_permission": False,
            },
            "status": "framed",
            "gates_declared": declared if declared is not None else ["mesh", "delivery"],
            "inputs": [],
        },
    )
    _write_json(
        evidence / "gates.json",
        {
            "contract_revision": 4,
            "gates": gates
            if gates is not None
            else [
                {
                    "name": "mesh",
                    "verdict": "EVIDENCE-COMPLETE",
                    "reason": "measured mesh evidence",
                    "evidence": [],
                }
            ],
        },
    )
    _write_json(evidence / "outputs.json", {"outputs": [], "figures": []})
    (evidence / "events.jsonl").write_text(
        events
        if events is not None
        else json.dumps({"utc": "2026-12-13T05:20:01Z", "action": "init_run", "status": "success"}) + "\n",
        encoding="utf-8",
    )
    _write_json(
        evidence / "current.json",
        {
            "schema": "run-layout/1",
            "result_version": current_version,
            "status": "pending-signoff",
        },
    )
    _write_json(
        evidence / "manifest.json",
        {"schema": "run-layout/1", "current": {"result_version": current_version}, "artifacts": {}},
    )
    return run_dir


class DashboardProjectionAdapterTest(unittest.TestCase):
    def _detail(self, handler_cls, project: str, run_id: str) -> dict:
        status, _, body = _DummyHandler.dispatch(handler_cls, f"/api/runs/{project}/{run_id}")
        self.assertEqual(status, 200, body)
        return json.loads(body.decode("utf-8"))

    def test_new_layout_and_root_runs_are_discovered_and_readable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project_run = _make_new_layout_run(base, "demo", "new-layout-1213-0520")
            root_run = _make_new_layout_run(base, srv.ROOT_PROJECT, "root-run-1213-0530")
            handler_cls = srv.make_handler(base, srv.WEB_DIR)

            status, _, body = _DummyHandler.dispatch(handler_cls, "/api/runs")
            self.assertEqual(status, 200)
            runs = json.loads(body.decode("utf-8"))["runs"]
            self.assertEqual(
                {(row["project"], row["run_id"]) for row in runs},
                {("demo", project_run.name), (srv.ROOT_PROJECT, root_run.name)},
            )
            for project, run_id in (("demo", project_run.name), (srv.ROOT_PROJECT, root_run.name)):
                detail = self._detail(handler_cls, project, run_id)
                self.assertEqual(detail["human_summary"]["current"]["result_version"], "v2")
                self.assertTrue(detail["human_summary"]["evidence"]["status"])
                status_signoff, _, _ = _DummyHandler.dispatch(
                    handler_cls, f"/api/signoff/{project}/{run_id}"
                )
                self.assertEqual(status_signoff, 200)

            root_detail = self._detail(handler_cls, srv.ROOT_PROJECT, root_run.name)
            self.assertEqual(root_detail["run"]["run_id"], root_run.name)

    def test_fingerprint_tracks_current_manifest_and_consumed_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run_dir = _make_new_layout_run(base, "demo", "fingerprint-1213-0600")
            evidence = run_dir / ".evidence"
            handler_cls = srv.make_handler(base, srv.WEB_DIR)
            detail = self._detail(handler_cls, "demo", run_dir.name)
            fingerprint = detail["fingerprint"]

            mutations = [
                (
                    evidence / "current.json",
                    {"schema": "run-layout/1", "result_version": "v2", "status": "signed"},
                ),
                (
                    evidence / "manifest.json",
                    {
                        "schema": "run-layout/1",
                        "current": {"result_version": "v2"},
                        "artifacts": {"mesh": {"path": "derived/mesh.json", "sha256": "abc"}},
                    },
                ),
                (
                    evidence / "gates.json",
                    {
                        "contract_revision": 4,
                        "gates": [
                            {
                                "name": "mesh",
                                "verdict": "EVIDENCE-COMPLETE",
                                "reason": "changed reason",
                                "evidence": [],
                            }
                        ],
                    },
                ),
                (evidence / "outputs.json", {"outputs": [{"path": "results/v2/tables/x.csv"}], "figures": []}),
            ]
            for path, payload in mutations:
                _write_json(path, payload)
                refreshed = self._detail(handler_cls, "demo", run_dir.name)
                self.assertNotEqual(fingerprint, refreshed["fingerprint"], path.name)
                fingerprint = refreshed["fingerprint"]

            with (evidence / "events.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"action": "complete_post", "status": "success"}) + "\n")
            refreshed = self._detail(handler_cls, "demo", run_dir.name)
            self.assertNotEqual(fingerprint, refreshed["fingerprint"])

    def test_detail_and_signoff_share_one_projection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run_dir = _make_new_layout_run(base, "demo", "shared-1213-0610")
            handler_cls = srv.make_handler(base, srv.WEB_DIR)

            detail = self._detail(handler_cls, "demo", run_dir.name)
            status, _, body = _DummyHandler.dispatch(
                handler_cls, f"/api/signoff/demo/{run_dir.name}"
            )
            self.assertEqual(status, 200)
            signoff = json.loads(body.decode("utf-8"))
            self.assertEqual(detail["signoff"], signoff["signoff"])
            self.assertEqual(detail["fingerprint"], signoff["fingerprint"])
            for key in ("overall_verdict", "missing_gates", "evidence_status", "current"):
                self.assertEqual(detail["human_summary"][key], signoff["human_summary"][key])

    def test_detail_projection_is_built_once_per_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run_dir = _make_new_layout_run(base, "demo", "once-1213-0620")
            with patch.object(srv, "_build_run_detail", wraps=srv._build_run_detail) as build:
                detail = srv.load_run_detail("demo", run_dir.name, base)
            self.assertIsNotNone(detail)
            self.assertEqual(build.call_count, 1)

    def test_readme_index_cli_and_dashboard_agree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run_dir = _make_new_layout_run(
                base,
                "demo",
                "parity-1213-0630",
                current_version="v2",
                events="not-json\n"
                + json.dumps({"action": "init_run", "status": "success"})
                + "\n",
            )
            handler_cls = srv.make_handler(base, srv.WEB_DIR)
            dashboard = self._detail(handler_cls, "demo", run_dir.name)["human_summary"]

            readme = render_human_summary(run_dir)
            runs_dir = base / "projects" / "demo" / "runs"
            index_path = rebuild_run_index(runs_dir)
            cli = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "checks" / "run_summary.py"),
                    str(run_dir),
                    "--json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            self.assertEqual(cli.returncode, 0, cli.stderr)
            cli_summary = json.loads(cli.stdout)

            for key in ("overall_verdict", "missing_gates", "evidence_status"):
                self.assertEqual(cli_summary[key], dashboard[key], key)
            self.assertEqual(
                cli_summary["current"]["result_version"],
                dashboard["current"]["result_version"],
            )
            self.assertEqual(cli_summary["event_count"], 1)

            self.assertIn(f"- Overall verdict: `{dashboard['overall_verdict']}`", readme)
            self.assertIn(f"- Evidence status: `{dashboard['evidence_status']}`", readme)
            self.assertIn(
                f"- Missing declared gates: {', '.join(dashboard['missing_gates']) or '无'}",
                readme,
            )
            self.assertIn(
                f"- 当前 Result Version: `{dashboard['current']['result_version']}`", readme
            )
            self.assertIn("事件数: 1", readme)

            rows = [
                line
                for line in index_path.read_text(encoding="utf-8").splitlines()
                if line.startswith("| ") and run_dir.name in line
            ]
            self.assertEqual(len(rows), 1, index_path.read_text(encoding="utf-8"))
            self.assertIn(f"overall={dashboard['overall_verdict']}", rows[0])
            self.assertIn(f"evidence={dashboard['evidence_status']}", rows[0])
            self.assertIn(
                f"missing={','.join(dashboard['missing_gates']) or '无'}", rows[0]
            )


class SimDashboardServerTest(unittest.TestCase):
    def setUp(self):
        self.handler_cls = srv.make_handler(srv.ROOT, srv.WEB_DIR)

    @unittest.skipUnless(
        (srv.WEB_DIR / "index.html").is_file(),
        "web/sim-dashboard not migrated to this workspace",
    )
    def test_index_and_static_assets_served(self):
        status, headers, body = _DummyHandler.dispatch(self.handler_cls, "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn("Fluent 仿真全流程", body.decode("utf-8"))

        status_js, _, js_body = _DummyHandler.dispatch(self.handler_cls, "/app.js")
        self.assertEqual(status_js, 200)
        js_text = js_body.decode("utf-8")
        self.assertIn("ADAPTIVE_SCENARIO", js_text)
        self.assertIn("ckpt-800", js_text)
        self.assertIn("0.3 → 0.2", js_text)
        self.assertIn("1e-2 → 1e-4", js_text)

    def test_static_assets_served_from_custom_web_dir(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            web_dir = Path(tmp)
            (web_dir / "index.html").write_text("<html><body>Fluent Dashboard</body></html>", encoding="utf-8")
            (web_dir / "app.js").write_text("const READY = true;\n", encoding="utf-8")
            handler_cls = srv.make_handler(srv.ROOT, web_dir)

            status, headers, body = _DummyHandler.dispatch(handler_cls, "/")
            self.assertEqual(status, 200)
            self.assertIn("text/html", headers.get("Content-Type", ""))
            self.assertIn("Fluent Dashboard", body.decode("utf-8"))

            status_js, js_headers, js_body = _DummyHandler.dispatch(handler_cls, "/app.js")
            self.assertEqual(status_js, 200)
            self.assertIn("javascript", js_headers.get("Content-Type", ""))
            self.assertIn("READY", js_body.decode("utf-8"))

            status_esc, _, _ = _DummyHandler.dispatch(handler_cls, "/../AGENTS.md")
            self.assertEqual(status_esc, 404)

    def test_runs_api_and_detail_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _make_new_layout_run(base, "demo", "fixture")
            handler = srv.make_handler(base, srv.WEB_DIR)
            status, _, body = _DummyHandler.dispatch(handler, "/api/runs")
            self.assertEqual(status, 200)
            runs = json.loads(body.decode("utf-8"))["runs"]
            self.assertGreaterEqual(len(runs), 1)
            first = runs[0]
            status_d, _, body_d = _DummyHandler.dispatch(
                handler, f"/api/runs/{first['project']}/{first['run_id']}"
            )
            self.assertEqual(status_d, 200)
            detail = json.loads(body_d.decode("utf-8"))
            self.assertEqual(detail["run_id"], first["run_id"])
            self.assertTrue(detail["fingerprint"])

    def test_blocks_path_traversal_and_server_info(self):
        for bad in ("/api/artifact?path=../AGENTS.md", "/api/artifact?path=projects/server-info.txt"):
            status, _, _ = _DummyHandler.dispatch(self.handler_cls, bad)
            self.assertEqual(status, 403)

    def test_p0_caption_discovery_and_live_readonly_apis(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            cap_run = tmp_root / "projects" / "stack-legacy" / "runs" / "caption-norm-20261122T0018Z"
            (cap_run / "captions").mkdir(parents=True)
            (cap_run / "figures").mkdir(parents=True)
            (cap_run / "figures" / "fig1.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (cap_run / "figures" / "render-receipt.json").write_text(
                json.dumps(
                    {
                        "receipts": [
                            {
                                "scene": "fig1",
                                "renderer": "pyvista",
                                "effective_dpi_x": 600.0,
                                "effective_dpi_y": 600.0,
                                "pixels": [1200, 900],
                                "publication_mode": True,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            (cap_run / "captions" / "captions.json").write_text(
                json.dumps({"captions": [{"scene": "fig1", "renderer": "pyvista", "text": "Fig 1."}]}),
                encoding="utf-8",
            )
            (cap_run / "caption-qc.json").write_text(json.dumps({"status": "EVIDENCE-COMPLETE"}), encoding="utf-8")

            ops_run = tmp_root / "projects" / "stack-legacy" / "runs" / "phase-ab-pub-gci-20261122T0005Z"
            ops_run.mkdir(parents=True)
            (ops_run / "run.json").write_text(json.dumps({"mode": "post-only"}), encoding="utf-8")
            (ops_run / "benchmark-summary.json").write_text(json.dumps({"loads": ["60", "80", "100"]}), encoding="utf-8")
            for rel, val in (
                ("yplus/yplus100.json", {"yplus": 100}),
                ("yplus/yplus1.json", {"yplus": 1}),
                ("gci/gci.json", {"gci_pct": 1.2}),
            ):
                p = ops_run / "derived" / "ops" / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(val), encoding="utf-8")

            handler_cls = srv.make_handler(tmp_root, srv.WEB_DIR)

            # 1. Caption-only run is discovered & returns captions + caption_qc + DPI
            status, _, body = _DummyHandler.dispatch(handler_cls, "/api/runs")
            self.assertEqual(status, 200)
            run_ids = {r["run_id"] for r in json.loads(body.decode("utf-8"))["runs"]}
            self.assertIn("caption-norm-20261122T0018Z", run_ids)

            status_c, _, body_c = _DummyHandler.dispatch(
                handler_cls, "/api/runs/stack-legacy/caption-norm-20261122T0018Z"
            )
            self.assertEqual(status_c, 200)
            detail = json.loads(body_c.decode("utf-8"))
            self.assertIsNotNone(detail["captions"])
            self.assertEqual(detail["caption_qc"]["status"], "EVIDENCE-COMPLETE")
            self.assertGreaterEqual(len(detail["figures"]), 1)
            self.assertEqual(detail["figures"][0]["effective_dpi_x"], 600.0)
            self.assertTrue(detail["figures"][0]["publication_mode"])

            status_art, _, _ = _DummyHandler.dispatch(
                handler_cls,
                "/api/artifact?path=projects/stack-legacy/runs/caption-norm-20261122T0018Z/figures/fig1.png",
            )
            self.assertEqual(status_art, 200)
            status_trav, _, _ = _DummyHandler.dispatch(handler_cls, "/api/artifact?path=../AGENTS.md")
            self.assertEqual(status_trav, 403)

            # 2. Multi-file ops directory is discovered
            status_p, _, body_p = _DummyHandler.dispatch(
                handler_cls, "/api/runs/stack-legacy/phase-ab-pub-gci-20261122T0005Z"
            )
            self.assertEqual(status_p, 200)
            ops = json.loads(body_p.decode("utf-8"))["ops"]
            self.assertGreaterEqual(len(ops), 3)

            # 3. /api/plan-bl returns boundary layer plan
            status_bl, _, body_bl = _DummyHandler.dispatch(
                handler_cls, "/api/plan-bl?velocity=14.35&length=7.8&target_yplus=100"
            )
            self.assertEqual(status_bl, 200)
            bl = json.loads(body_bl.decode("utf-8"))
            self.assertAlmostEqual(bl["first_cell_height_mm"], 6.354, places=2)

            # 4. /api/diagnose runs M2 Error Locator on pasted snippet
            status_dg, _, body_dg = _DummyHandler.dispatch(
                handler_cls, "/api/diagnose?text=Error%3A+negative+cell+volume+detected"
            )
            self.assertEqual(status_dg, 200)
            dg = json.loads(body_dg.decode("utf-8"))
            self.assertEqual(dg["verdict"], "escalate")
            self.assertTrue(any(f["id"] == "EL-02" for f in dg["findings"]))

            # 5. /api/multi-load returns M3 benchmark
            status_ml, _, body_ml = _DummyHandler.dispatch(handler_cls, "/api/multi-load")
            self.assertEqual(status_ml, 200)
            ml = json.loads(body_ml.decode("utf-8"))
            self.assertIsNotNone(ml["benchmark"])

    def test_p2_solver_event_logger_produces_dashboard_events(self):
        import tempfile
        from omp_platform import solver_event_logger

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            logger = solver_event_logger.SolverEventLogger(run_dir)
            logger.linear_tol_schedule(phase_label="explore", before=1e-4, after=1e-2, iteration=200, reason="relax early")
            logger.checkpoint_save(checkpoint="ckpt-800", iteration=800, reason="stable checkpoint")
            logger.checkpoint_rollback(from_iter=850, to_checkpoint="ckpt-800", reason="continuity oscillation")
            logger.urf_step_down(equation="pressure", before=0.3, after=0.2, checkpoint="ckpt-800", reason="single-var step-down", readback=0.2)
            logger.dt_halve(before_s=0.02, after_s=0.01, checkpoint="ckpt-800", reason="CFL control", readback=0.01)
            events = srv._read_jsonl(run_dir / "events.jsonl")
            self.assertEqual(len(events), 5)
            self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4, 5])
            self.assertEqual(events[3]["before"], 0.3)
            self.assertEqual(events[3]["after"], 0.2)

    def test_signoff_cockpit_api_aggregates_gates_recovery_metrics_and_reviews(self):
        import tempfile
        from omp_platform import solver_event_logger

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            run_dir = tmp_root / "projects" / "stack-legacy" / "runs" / "signoff-case-20261126T0000Z"
            (run_dir / "derived").mkdir(parents=True)
            (run_dir / "reviews").mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"mode": "fresh-solve"}), encoding="utf-8")
            (run_dir / "gates.json").write_text(
                json.dumps(
                    {
                        "gates": [
                            {"name": "mesh", "verdict": "EVIDENCE-COMPLETE"},
                            {"name": "conservation", "verdict": "EVIDENCE-COMPLETE"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            (run_dir / "derived" / "fluxes.json").write_text(
                json.dumps({"accuracy": "flux-report", "relative": 1.2e-5, "reported_net": 1e-6, "recomputed_net": 1e-6}),
                encoding="utf-8",
            )
            (run_dir / "derived" / "metrics_bus.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "finite_ok": True,
                        "channels_used": ["flux_file", "report_definition"],
                        "conservation": {
                            "source_channel": "flux_file",
                            "reported_net": 1e-6,
                            "recomputed_net": 1e-6,
                            "relative_imbalance": 1.2e-5,
                        },
                    }
                ),
                encoding="utf-8",
            )
            (run_dir / "derived" / "recovery_plan.json").write_text(
                json.dumps({"state": "ROLLBACK_AND_TUNE", "attempts_used": 1}),
                encoding="utf-8",
            )
            logger = solver_event_logger.SolverEventLogger(run_dir)
            logger.checkpoint_rollback(from_iter=850, to_checkpoint="ckpt-800", reason="oscillation")
            logger.urf_step_down(equation="pressure", before=0.3, after=0.2, checkpoint="ckpt-800", reason="step")
            (run_dir / "reviews" / "review_summary.json").write_text(
                json.dumps(
                    {
                        "status": "PASS",
                        "chain_intact": True,
                        "packet_count": 6,
                        "dissent_count": 1,
                        "final_ai_verdict": "recommend-evidence-complete",
                        "severity_counts": {"blocker": 0, "major": 1, "minor": 0, "info": 0},
                    }
                ),
                encoding="utf-8",
            )
            (run_dir / "reviews" / "decision_audit_trail.md").write_text("# Audit Trail\n", encoding="utf-8")

            handler_cls = srv.make_handler(tmp_root, srv.WEB_DIR)
            st_so, _, body_so = _DummyHandler.dispatch(
                handler_cls, "/api/signoff/stack-legacy/signoff-case-20261126T0000Z"
            )
            self.assertEqual(st_so, 200)
            payload = json.loads(body_so.decode("utf-8"))
            signoff = payload["signoff"]
            self.assertTrue(signoff["human_signoff_required"])
            self.assertTrue(signoff["ai_cannot_award_pass"])
            self.assertEqual(signoff["gates_summary"]["evidence_complete_count"], 2)
            self.assertEqual(signoff["conservation_summary"]["source_channel"], "flux_file")
            self.assertEqual(signoff["recovery_summary"]["rollback_count"], 1)
            self.assertEqual(signoff["recovery_summary"]["latest_state"], "ROLLBACK_AND_TUNE")
            self.assertTrue(signoff["review_summary"]["chain_intact"])
            self.assertEqual(signoff["review_summary"]["dissent_count"], 1)
            self.assertTrue(signoff["review_summary"]["has_audit_trail"])
            self.assertEqual(signoff["blockers"], [])


if __name__ == "__main__":
    unittest.main()
