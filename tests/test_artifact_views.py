"""Contracts for the read-only artifact list/show/export seam."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform.artifact_views import export_artifact, list_artifacts, show_artifact  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402


def _make_run(base: Path) -> tuple[Path, RunArtifactStore]:
    run_dir = base / "run"
    run_dir.mkdir()
    (run_dir / ".evidence").mkdir()
    return run_dir, RunArtifactStore(run_dir)


def _add_artifact(
    run_dir: Path,
    store: RunArtifactStore,
    canonical_id: str,
    rel_path: str,
    content: str | bytes,
    *,
    kind: str,
    step: str,
    result_version: str = "v1",
) -> dict:
    physical = store.layout.map_path(rel_path, result_version)
    physical.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        physical.write_bytes(content)
    else:
        with physical.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    return store.register_artifact(
        canonical_id,
        rel_path,
        kind=kind,
        step=step,
        producer="artifact-view-test",
        version=result_version,
    )


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class ArtifactViewTests(unittest.TestCase):
    def test_module_imports_without_fluent_runtime(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import omp_platform.artifact_views as m; "
                "assert callable(m.list_artifacts); "
                "assert callable(m.show_artifact); "
                "assert callable(m.export_artifact)",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_list_filters_artifact_metadata_without_contents(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir, store = _make_run(base)
            _add_artifact(
                run_dir,
                store,
                "res_summary",
                "derived/summary.json",
                '{"metric": 1}',
                kind="report",
                step="validate_results",
            )
            _add_artifact(
                run_dir,
                store,
                "conv_report",
                "derived/convergence.md",
                "converged",
                kind="report",
                step="audit_convergence_conservation",
            )
            _add_artifact(
                run_dir,
                store,
                "fig_mesh",
                "figures/mesh.png",
                b"png-bytes",
                kind="figure",
                step="render_and_audit_figures",
                result_version="v2",
            )

            all_artifacts = list_artifacts(run_dir)
            self.assertEqual(all_artifacts["count"], 3)
            self.assertEqual(
                [item["id"] for item in all_artifacts["artifacts"]],
                ["conv_report", "fig_mesh", "res_summary"],
            )
            self.assertNotIn("text", all_artifacts["artifacts"][0])
            self.assertNotIn('{"metric": 1}', str(all_artifacts["artifacts"]))

            by_step = list_artifacts(run_dir, step="validate_results")
            self.assertEqual([item["id"] for item in by_step["artifacts"]], ["res_summary"])
            self.assertEqual(by_step["filters"]["step"], "validate_results")

            by_kind_version = list_artifacts(run_dir, kind="figure", result_version="v2")
            self.assertEqual([item["id"] for item in by_kind_version["artifacts"]], ["fig_mesh"])

            self.assertEqual(
                list_artifacts(run_dir, kind="figure", result_version="v1")["artifacts"],
                [],
            )

    def test_show_text_is_bounded_and_hashed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir, store = _make_run(base)
            content = "0123456789" * 10
            _add_artifact(
                run_dir,
                store,
                "note",
                "derived/note.md",
                content,
                kind="report",
                step="validate_results",
            )

            preview = show_artifact(run_dir, "derived/note.md", max_bytes=12)
            self.assertEqual(preview["media_type"], "text")
            self.assertEqual(preview["text"], content[:12])
            self.assertTrue(preview["truncated"])
            self.assertEqual(preview["size"], len(content))
            self.assertEqual(preview["sha256"], _sha(content.encode("utf-8")))

            full = show_artifact(run_dir, "derived/note.md", max_bytes=4096)
            self.assertEqual(full["text"], content)
            self.assertFalse(full["truncated"])

    def test_show_binary_returns_metadata_and_no_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir, store = _make_run(base)
            payload = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
            _add_artifact(
                run_dir,
                store,
                "mesh_figure",
                "figures/mesh.png",
                payload,
                kind="figure",
                step="render_and_audit_figures",
            )

            result = show_artifact(run_dir, "figures/mesh.png")
            self.assertEqual(result["media_type"], "binary")
            self.assertIsNone(result["text"])
            self.assertNotIn("bytes", result)
            self.assertNotIn("content", result)
            self.assertEqual(result["sha256"], _sha(payload))
            self.assertEqual(result["size"], len(payload))
            self.assertTrue(result["truncated"])

    def test_show_rejects_paths_that_escape_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir, _store = _make_run(base)
            outside = base / "outside.txt"
            outside.write_text("secret", encoding="utf-8")

            with self.assertRaises(ValueError):
                show_artifact(run_dir, "../outside.txt")
            with self.assertRaises(ValueError):
                show_artifact(run_dir, outside)
            with self.assertRaises(ValueError):
                export_artifact(run_dir, "../outside.txt", base / "copied.txt")
            self.assertEqual(outside.read_text(encoding="utf-8"), "secret")
            self.assertFalse((base / "copied.txt").exists())

    def test_export_refuses_existing_destination_unless_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir, store = _make_run(base)
            content = "a,b\n1,2\n"
            _add_artifact(
                run_dir,
                store,
                "table",
                "derived/table.csv",
                content,
                kind="table",
                step="validate_results",
            )
            destination = base / "exports" / "table.csv"

            result = export_artifact(run_dir, "derived/table.csv", destination)
            self.assertEqual(destination.read_text(encoding="utf-8"), content)
            self.assertEqual(result["source_sha256"], _sha(content.encode("utf-8")))
            self.assertEqual(result["destination_sha256"], _sha(content.encode("utf-8")))
            self.assertEqual(result["source_size"], len(content))
            self.assertEqual(result["destination_size"], len(content))
            self.assertFalse(result["overwritten"])

            destination.write_text("mutated", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                export_artifact(run_dir, "derived/table.csv", destination)
            self.assertEqual(destination.read_text(encoding="utf-8"), "mutated")

            replaced = export_artifact(run_dir, "derived/table.csv", destination, overwrite=True)
            self.assertEqual(destination.read_text(encoding="utf-8"), content)
            self.assertTrue(replaced["overwritten"])
            self.assertEqual(replaced["source_sha256"], replaced["destination_sha256"])

    def test_export_rejects_destination_inside_source_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir, store = _make_run(base)
            _add_artifact(
                run_dir,
                store,
                "table",
                "derived/table.csv",
                "x\n",
                kind="table",
                step="validate_results",
            )
            inside = run_dir / "exports" / "table.csv"

            with self.assertRaises(ValueError):
                export_artifact(run_dir, "derived/table.csv", inside, overwrite=True)
            self.assertFalse(inside.exists())
            self.assertFalse((run_dir / "exports").exists())


if __name__ == "__main__":
    unittest.main()
