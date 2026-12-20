"""Public-interface tests for evidence-store concurrency, identity and intents (ES-3)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (ROOT, SCRIPTS, ROOT / "scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import check_architecture_contracts as contracts  # noqa: E402
from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform import figure_pipeline as fp  # noqa: E402
from omp_platform.evidence_io import (  # noqa: E402
    ArtifactCollisionError,
    CommitIntent,
    RunArtifactStore,
    resolve_result_output_dir,
)
from omp_platform.recovery_state_machine import evaluate_recovery_step  # noqa: E402
from pyfluent_mcp_compat._adapter_base import (  # noqa: E402
    RESULT_MARKER,
    ScriptRun,
    VIZ_WORKER_ENV,
)
from pyfluent_mcp_compat.adapter_viz import render_case_figure_tool  # noqa: E402

_RUN = "pyfluent_mcp_compat._adapter_base.run_script"
_HEALTHY_TRN = """iter continuity x-velocity
""" + "\n".join(f"{100 + i} {1e-3 / (i + 1):.3e} 1.0e-05" for i in range(12)) + "\n"


def _init_run(base: Path, name: str = "run") -> Path:
    run_dir = base / name
    init_run(run_dir, mode="post-only", decision="evidence store es3")
    return run_dir


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _child(payload: dict) -> ScriptRun:
    return ScriptRun(
        returncode=0,
        stdout=RESULT_MARKER + json.dumps(payload),
        stderr="",
        timed_out=False,
    )


class _Proc:
    returncode = 0
    stdout = ""
    stderr = ""


class ConcurrentCommitTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = _init_run(Path(self._tmp.name))

    def test_parallel_commits_keep_both_manifest_entries_and_current(self) -> None:
        barrier = threading.Barrier(2)

        def commit(store: RunArtifactStore, key: str, value: int) -> dict:
            barrier.wait(timeout=5)
            return store.commit_artifact(
                f"derived/{key}.json",
                {"value": value},
                canonical_id=key,
                kind="report",
                step="test",
                producer="test",
            )

        stores = [RunArtifactStore(self.run_dir), RunArtifactStore(self.run_dir)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(commit, stores[0], "alpha", 1),
                pool.submit(commit, stores[1], "beta", 2),
            ]
            results = [future.result(timeout=20) for future in futures]

        self.assertEqual({item["canonical_id"] for item in results}, {"alpha", "beta"})
        manifest = _load_json(self.run_dir / ".evidence" / "manifest.json")
        self.assertEqual(set(manifest["artifacts"]), {"alpha", "beta"})
        current = _load_json(self.run_dir / ".evidence" / "current.json")
        self.assertEqual(current["result_version"], "v1")
        outputs = _load_json(self.run_dir / ".evidence" / "outputs.json")["outputs"]
        self.assertEqual(
            {item["path"] for item in outputs},
            {"derived/alpha.json", "derived/beta.json"},
        )

    def test_parallel_new_version_and_replace_keep_both_entries(self) -> None:
        barrier = threading.Barrier(2)

        def commit(store: RunArtifactStore, key: str, new_version: bool) -> dict:
            barrier.wait(timeout=5)
            return store.commit_artifact(
                f"derived/{key}.json",
                {"key": key},
                canonical_id=key,
                new_version=new_version,
            )

        stores = [RunArtifactStore(self.run_dir), RunArtifactStore(self.run_dir)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(commit, stores[0], "new", True),
                pool.submit(commit, stores[1], "replace", False),
            ]
            results = [future.result(timeout=20) for future in futures]

        self.assertEqual(results[0]["result_version"], "v2")
        self.assertIn(results[1]["result_version"], {"v1", "v2"})
        current = _load_json(self.run_dir / ".evidence" / "current.json")
        self.assertEqual(current["result_version"], "v2")
        manifest = _load_json(self.run_dir / ".evidence" / "manifest.json")
        self.assertEqual(set(manifest["artifacts"]), {"new", "replace"})
        self.assertEqual(manifest["artifacts"]["new"]["result_version"], "v2")

    def test_parallel_receipt_commits_preserve_both(self) -> None:
        barrier = threading.Barrier(2)

        def commit(store: RunArtifactStore, tool: str) -> dict:
            barrier.wait(timeout=5)
            return store.commit_receipt({"n": tool}, tool=tool)

        stores = [RunArtifactStore(self.run_dir), RunArtifactStore(self.run_dir)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(commit, stores[0], "a"), pool.submit(commit, stores[1], "b")]
            for future in futures:
                future.result(timeout=20)

        manifest = _load_json(self.run_dir / ".evidence" / "manifest.json")
        self.assertEqual(len(manifest["artifacts"]), 2)

    def test_parallel_register_output_keeps_both_entries(self) -> None:
        barrier = threading.Barrier(2)
        stores = [RunArtifactStore(self.run_dir), RunArtifactStore(self.run_dir)]

        def register(store: RunArtifactStore, name: str, kind: str) -> dict:
            locator = f"derived/{name}.json"
            store.write_json(locator, {"n": 1})
            barrier.wait(timeout=5)
            result = store.register_output(
                locator, kind=kind, producer="test", sources=()
            )
            assert result is not None
            return result

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(register, stores[0], "left", "report"),
                pool.submit(register, stores[1], "right", "data"),
            ]
            for future in futures:
                future.result(timeout=20)

        evidence = self.run_dir / ".evidence"
        outputs = _load_json(evidence / "outputs.json")["outputs"]
        self.assertEqual(
            {item["path"] for item in outputs},
            {"derived/left.json", "derived/right.json"},
        )
        manifest = _load_json(evidence / "manifest.json")
        self.assertEqual(
            set(manifest["artifacts"]),
            {"report:derived/left.json", "data:derived/right.json"},
        )


class CorruptManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = _init_run(Path(self._tmp.name))
        self.store = RunArtifactStore(self.run_dir)
        self.store.commit_artifact(
            "derived/keep.json", {"n": 1}, canonical_id="keep"
        )
        self.manifest_path = self.run_dir / ".evidence" / "manifest.json"
        self.manifest_path.write_text("{ not json", encoding="utf-8")

    def test_mutation_paths_fail_closed_without_resetting_manifest(self) -> None:
        current_path = self.run_dir / ".evidence" / "current.json"
        before = current_path.read_bytes()
        with self.assertRaises(ValueError):
            self.store.commit_artifact(
                "derived/new.json", {"n": 2}, canonical_id="new"
            )
        with self.assertRaises(ValueError):
            self.store.layout.write_current("v2")
        self.assertEqual(self.manifest_path.read_text(encoding="utf-8"), "{ not json")
        self.assertEqual(current_path.read_bytes(), before)

    def test_compatibility_read_degrades_without_raising(self) -> None:
        self.assertEqual(self.store.layout.read_manifest()["artifacts"], {})
        with self.assertRaises(ValueError):
            self.store.layout.load_manifest()
        from omp_platform.artifact_views import list_artifacts

        self.assertEqual(list_artifacts(self.run_dir)["artifacts"], [])


class IdentityTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = RunArtifactStore(_init_run(Path(self._tmp.name)))

    def test_register_output_uses_path_and_kind_identity(self) -> None:
        self.store.write_json("derived/a.json", {"n": 1})
        self.store.write_text_atomic("figures/a.png", "image")
        self.store.register_output("derived/a.json", kind="report", producer="t", sources=())
        self.store.register_output("figures/a.png", kind="figure", producer="t", sources=())

        manifest = _load_json(self.store.run_dir / ".evidence" / "manifest.json")
        keys = set(manifest["artifacts"])
        self.assertEqual(len(keys), 2)
        self.assertIn("report:derived/a.json", keys)
        self.assertIn("figure:figures/a.png", keys)

    def test_canonical_id_collision_fails_closed(self) -> None:
        self.store.commit_artifact(
            "derived/x.json", {"n": 1}, canonical_id="shared", kind="report"
        )
        with self.assertRaises(ArtifactCollisionError) as caught:
            self.store.commit_artifact(
                "figures/x.json", {"n": 2}, canonical_id="shared", kind="figure"
            )
        self.assertEqual(caught.exception.error["error_code"], "artifact_collision")
        manifest = _load_json(self.store.run_dir / ".evidence" / "manifest.json")
        self.assertEqual(manifest["artifacts"]["shared"]["identity"], "report:derived/x.json")


class CommitIntentTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = _init_run(Path(self._tmp.name))
        self.store = RunArtifactStore(self.run_dir)

    def _manifest(self) -> dict:
        return _load_json(self.run_dir / ".evidence" / "manifest.json")

    def test_replace_current_overwrites_same_version(self) -> None:
        first = self.store.commit_artifact(
            "derived/a.json", {"n": 1}, canonical_id="a", intent=CommitIntent.REPLACE_CURRENT
        )
        second = self.store.commit_artifact(
            "derived/a.json", {"n": 2}, canonical_id="a", intent=CommitIntent.REPLACE_CURRENT
        )
        self.assertEqual([first["result_version"], second["result_version"]], ["v1", "v1"])
        physical = self.run_dir / second["physical_path"]
        self.assertEqual(_load_json(physical), {"n": 2})
        self.assertEqual(self._manifest()["artifacts"]["a"]["sha256"], second["sha256"])

    def test_new_version_preserves_prior_bytes(self) -> None:
        first = self.store.commit_artifact(
            "derived/a.json", {"n": 1}, canonical_id="a", intent=CommitIntent.REPLACE_CURRENT
        )
        newer = self.store.commit_artifact(
            "derived/a.json", {"n": 2}, canonical_id="a", intent=CommitIntent.NEW_VERSION
        )
        self.assertEqual([first["result_version"], newer["result_version"]], ["v1", "v2"])
        self.assertEqual(_load_json(self.run_dir / first["physical_path"]), {"n": 1})
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "current.json")["result_version"], "v2"
        )

    def test_idempotent_key_duplicate_changes_nothing(self) -> None:
        self.store.commit_artifact(
            "derived/a.json", {"n": 1}, canonical_id="a", intent=CommitIntent.IDEMPOTENT_KEY
        )
        evidence = self.run_dir / ".evidence"
        before = {
            name: (evidence / name).read_bytes()
            for name in ("outputs.json", "manifest.json", "current.json")
        }
        duplicate = self.store.commit_artifact(
            "derived/a.json", {"n": 1}, canonical_id="a", intent=CommitIntent.IDEMPOTENT_KEY
        )
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["intent"], CommitIntent.IDEMPOTENT_KEY)
        after = {
            name: (evidence / name).read_bytes()
            for name in before
        }
        self.assertEqual(after, before)

    def test_idempotent_key_rejects_different_content(self) -> None:
        first = self.store.commit_artifact(
            "derived/a.json", {"n": 1}, canonical_id="a", intent=CommitIntent.IDEMPOTENT_KEY
        )
        with self.assertRaises(ArtifactCollisionError):
            self.store.commit_artifact(
                "derived/a.json", {"n": 2}, canonical_id="a", intent=CommitIntent.IDEMPOTENT_KEY
            )
        self.assertEqual(
            _load_json(self.run_dir / first["physical_path"]), {"n": 1}
        )

    def test_unknown_intent_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.store.commit_artifact(
                "derived/a.json", {}, canonical_id="a", intent="silent-overwrite"
            )


class ProducerMigrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_recovery_plan_is_committed_through_store(self) -> None:
        run_dir = _init_run(self.base)
        transcript = self.base / "healthy.trn"
        transcript.write_text(_HEALTHY_TRN, encoding="utf-8")

        result = evaluate_recovery_step(
            run_dir, transcript, last_checkpoint="ckpt-100", write_plan=True
        )
        self.assertEqual(result["state"], "HEALTHY")

        store = RunArtifactStore(run_dir)
        plan = store.read_json("derived/recovery_plan.json")
        self.assertTrue(plan.ok, plan.error)
        self.assertEqual(plan.data["state"], "HEALTHY")
        manifest = _load_json(run_dir / ".evidence" / "manifest.json")
        self.assertEqual(
            manifest["artifacts"]["recovery_plan"]["identity"],
            "plan:derived/recovery_plan.json",
        )
        outputs = _load_json(run_dir / ".evidence" / "outputs.json")["outputs"]
        self.assertTrue(any(item["path"] == "derived/recovery_plan.json" for item in outputs))

    def test_legacy_recovery_plan_stays_in_derived_without_manifest(self) -> None:
        legacy = self.base / "legacy"
        legacy.mkdir()
        (legacy / "run.json").write_text('{"legacy": true}', encoding="utf-8")
        transcript = self.base / "legacy.trn"
        transcript.write_text(_HEALTHY_TRN, encoding="utf-8")

        evaluate_recovery_step(legacy, transcript, last_checkpoint="ckpt-100", write_plan=True)
        self.assertTrue((legacy / "derived" / "recovery_plan.json").is_file())
        self.assertFalse((legacy / ".evidence" / "manifest.json").exists())

    def test_figure_outputs_are_registered_through_store(self) -> None:
        run_dir = _init_run(self.base)
        out_dir = run_dir / "results" / "v1" / "figures"
        out_dir.mkdir(parents=True, exist_ok=True)
        spec = {
            "output": "figure.png",
            "name": "figure",
            "panels": [{"kind": "visual", "layers": [{"type": "contour", "cmap": "viridis"}]}],
            "dpi": 300,
        }

        def fake_run(command, **kwargs):
            (out_dir / "figure.png").write_bytes(b"png")
            return _Proc()

        with patch.object(fp.subprocess, "run", side_effect=fake_run), patch.object(
            fp, "critique_figure", return_value={"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        ), patch.object(fp, "_acceptance_status", return_value={"submission_ready": False}), patch.object(
            fp, "_figure_qc_status", return_value={"submission_ready": False}
        ), patch.object(
            fp, "refresh_human_views"
        ):
            result = fp.compose_publication_figure(
                spec=spec, out_dir=str(out_dir), journal="nature_double", max_autofix=0
            )

        self.assertEqual(result["status"], "ok", result)
        manifest = _load_json(run_dir / ".evidence" / "manifest.json")
        self.assertIn("figure:figures/figure.png", manifest["artifacts"])
        outputs = _load_json(run_dir / ".evidence" / "outputs.json")["outputs"]
        self.assertTrue(any(item["path"] == "figures/figure.png" for item in outputs))


class VizStoreMigrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_run_bound_scene_and_render_manifest_are_committed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run_dir = _init_run(base)
            out_dir, version = resolve_result_output_dir(run_dir / "results" / "v1" / "figures")
            case = base / "case.cas.h5"
            data = base / "case.dat.h5"
            worker = base / "worker.py"
            for path in (case, data, worker):
                path.write_bytes(b"x")
            png = out_dir / "p.png"
            payload = {
                "ok": True,
                "manifest": str(out_dir / "manifest.json"),
                "receipt": {
                    "renderer": "stub",
                    "receipts": [
                        {"scene": "p", "files": [str(png)]}
                    ],
                },
                "logs": {"extract_rc": 0, "render_rc": 0},
            }

            def child(*args, **kwargs):
                png.write_bytes(b"image")
                return _child(payload)

            with patch.dict(os.environ, {VIZ_WORKER_ENV: str(worker)}), patch(
                _RUN, side_effect=child
            ), patch("omp_platform.human_summary.write_human_summary"), patch(
                "omp_platform.run_index.upsert_run_index"
            ):
                result = await render_case_figure_tool(
                    None,
                    case=str(case),
                    data=str(data),
                    scene={"name": "p", "kind": "contour", "surfaces": ["wall"], "field": "SV_P"},
                    out_dir=str(out_dir),
                )

            self.assertEqual(result["status"], "ok", result)
            store = RunArtifactStore(run_dir)
            scenes = store.read_json("figures/scenes.json")
            self.assertTrue(scenes.ok, scenes.error)
            self.assertEqual(scenes.data[0]["name"], "p")
            manifest = _load_json(run_dir / ".evidence" / "manifest.json")
            self.assertIn("viz_scenes", manifest["artifacts"])
            self.assertIn(f"figure:figures/p.png", manifest["artifacts"])
            outputs = _load_json(run_dir / ".evidence" / "outputs.json")["outputs"]
            paths = {item["path"] for item in outputs}
            self.assertIn("figures/scenes.json", paths)
            self.assertIn("figures/p.png", paths)


class DirectWriteGuardTest(unittest.TestCase):
    def test_run_bound_producers_have_no_direct_writes(self) -> None:
        report = contracts.report_run_artifact_direct_writes(
            ROOT, paths=contracts.RUN_BOUND_PRODUCERS
        )
        self.assertEqual(report["bypasses"], [])

    def test_guard_reports_bypasses_and_allows_portable_adapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "bypass.py").write_text("target.write_text('x')\n", encoding="utf-8")
            (base / "adapter.py").write_text(
                "# omp-portable-adapter: portable figure input\n"
                "target.write_text('x')\n",
                encoding="utf-8",
            )
            report = contracts.report_run_artifact_direct_writes(
                base,
                paths=("bypass.py", "adapter.py"),
                portable_files={"adapter.py"},
                bootstrap_files=set(),
            )
        self.assertEqual(len(report["bypasses"]), 1)
        self.assertEqual(report["bypasses"][0]["rule"], "run-artifact-direct-write")
        self.assertEqual(len(report["portable_adapters"]), 1)


if __name__ == "__main__":
    unittest.main()
