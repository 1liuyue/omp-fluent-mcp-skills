"""M1-M4 architecture checks for the closed-loop publication figure pipeline (AR1)."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts", ROOT / "packages" / "omp-fluent-mcp" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from omp_platform.render import figure_acceptance  # noqa: E402
from omp_platform.render import journal_figure_audit  # noqa: E402
from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform import figure_pipeline as fp  # noqa: E402


class _Proc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _script_name(cmd: list[str]) -> str:
    for part in cmd:
        name = Path(str(part)).name
        if name in {"figure_composer.py", "journal_figure_audit.py", "figure_acceptance.py"}:
            return name
    return ""


def _fake_runner(
    calls: list[list[str]],
    *,
    audit_returncode: int = 0,
    audit_stderr: str = "",
    delegate=None,
):
    def run(cmd, **kwargs):
        calls.append(list(cmd))
        name = _script_name(cmd)
        if name == "journal_figure_audit.py":
            out = cmd[cmd.index("--out") + 1]
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            Path(out).write_text(
                json.dumps({"status": "EVIDENCE-COMPLETE", "overall_status": "EVIDENCE-COMPLETE"}),
                encoding="utf-8",
            )
            return _Proc(audit_returncode, "{}", audit_stderr)
        if name == "figure_composer.py":
            return _Proc(0, "", "")
        if delegate is not None:
            return delegate(cmd, **kwargs)
        return _Proc(0, "", "")

    return run


def _write_outputs(out_dir: Path, *, pdf_bytes: bytes = b"%PDF-1.4 fake") -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "figure.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (out_dir / "figure.pdf").write_bytes(pdf_bytes)


def _base_spec(**extra) -> dict:
    spec = {
        "output": "figure.png",
        "panels": [{"kind": "visual", "layers": [{"type": "contour", "cmap": "viridis"}]}],
        "dpi": 300,
    }
    spec.update(extra)
    return spec


def _audit_args(calls: list[list[str]]) -> tuple[str, str] | None:
    for cmd in calls:
        if _script_name(cmd) == "journal_figure_audit.py":
            return cmd[cmd.index("--publisher") + 1], cmd[cmd.index("--column") + 1]
    return None


class FigurePipelineArchitectureTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.out_dir = self.root / "out"

    def test_M1_nature_double_maps_to_audit_cli_args(self) -> None:
        _write_outputs(self.out_dir)
        spec = _base_spec()
        calls: list[list[str]] = []
        with patch.object(fp.subprocess, "run", side_effect=_fake_runner(calls)), patch.object(
            fp, "critique_figure", return_value={"verdict": "recommend-evidence-complete", "findings": []}
        ):
            result = fp.compose_publication_figure(
                spec=spec, out_dir=str(self.out_dir), journal="nature_double", max_autofix=0
            )

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(_audit_args(calls), ("nature", "2col"))
        self.assertEqual(result["journal_audit_args"], {"publisher": "nature", "column": "2col"})
        self.assertEqual(result["journal_preset"], "nature-2col")
        self.assertEqual(result["final_spec"]["journal_preset"], "nature-2col")
        self.assertNotIn("journal", result["final_spec"])
        self.assertNotIn("journal_preset", spec)

        png = self.root / "argparse_probe.png"
        from PIL import Image

        Image.new("RGB", (320, 240), "white").save(png, dpi=(600, 600))
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            rc = journal_figure_audit.main(
                ["--file", str(png), "--publisher", "nature", "--column", "2col"]
            )
        self.assertIn(rc, (0, 1), buffer.getvalue())
        self.assertNotIn("invalid choice", buffer.getvalue())

    def test_M2_low_dpi_revise_triggers_second_round(self) -> None:
        _write_outputs(self.out_dir)
        calls: list[list[str]] = []
        first = {
            "verdict": "revise",
            "findings": [{"code": "image.low-dpi", "severity": "major"}],
            "patch_ops": [{"path": "dpi", "value": 600}],
        }
        second = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        with patch.object(fp.subprocess, "run", side_effect=_fake_runner(calls)), patch.object(
            fp, "critique_figure", side_effect=[first, second]
        ):
            result = fp.compose_publication_figure(
                spec=_base_spec(), out_dir=str(self.out_dir), journal="nature_double", max_autofix=2
            )

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(len(result["rounds"]), 2)
        self.assertEqual(result["rounds"][0]["vision_verdict"], "revise")
        self.assertEqual(result["final_spec"]["dpi"], 600)
        round_one_spec = json.loads((self.out_dir / "figure_spec_round1.json").read_text(encoding="utf-8"))
        self.assertEqual(round_one_spec["dpi"], 600)
        self.assertTrue(any("patch dpi = 600" in line for line in result["autofix_log"]))

    def test_M3_patch_ops_replace_banned_cmap(self) -> None:
        _write_outputs(self.out_dir)
        calls: list[list[str]] = []
        first = {
            "verdict": "revise",
            "findings": [
                {"code": "colormap.banned", "severity": "blocker", "target": "panels[0].layers[0].cmap"}
            ],
            "patch_ops": [{"path": "panels[0].layers[0].cmap", "value": "cividis"}],
        }
        second = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        spec = _base_spec(panels=[{"kind": "visual", "layers": [{"type": "contour", "cmap": "jet"}]}])
        with patch.object(fp.subprocess, "run", side_effect=_fake_runner(calls)), patch.object(
            fp, "critique_figure", side_effect=[first, second]
        ):
            result = fp.compose_publication_figure(
                spec=spec, out_dir=str(self.out_dir), journal="nature_double", max_autofix=2
            )

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(len(result["rounds"]), 2)
        self.assertEqual(result["final_spec"]["panels"][0]["layers"][0]["cmap"], "cividis")
        round_one_spec = json.loads((self.out_dir / "figure_spec_round1.json").read_text(encoding="utf-8"))
        self.assertEqual(round_one_spec["panels"][0]["layers"][0]["cmap"], "cividis")
        self.assertTrue(any("panels[0].layers[0].cmap" in line for line in result["autofix_log"]))

    def test_M4_oversized_pdf_uses_style_rasterize_contours(self) -> None:
        _write_outputs(self.out_dir, pdf_bytes=b"0" * (5 * 1024 * 1024 + 1))
        calls: list[list[str]] = []
        first = {
            "verdict": "revise",
            "findings": [{"code": "pdf.size-budget", "severity": "major"}],
            "patch_ops": [{"path": "style.rasterize_contours", "value": True}],
        }
        second = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        with patch.object(fp.subprocess, "run", side_effect=_fake_runner(calls)), patch.object(
            fp, "critique_figure", side_effect=[first, second]
        ) as critic:
            result = fp.compose_publication_figure(
                spec=_base_spec(), out_dir=str(self.out_dir), journal="nature_double", max_autofix=2
            )

        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(len(result["rounds"]), 2)
        self.assertGreater(
            critic.call_args_list[0].kwargs["pdf_size_bytes"], 5 * 1024 * 1024
        )
        final_spec = result["final_spec"]
        self.assertIs(final_spec["style"]["rasterize_contours"], True)
        self.assertNotIn("rasterize_contours", final_spec)
        self.assertNotIn("tight_layout", final_spec)
        round_one_spec = json.loads((self.out_dir / "figure_spec_round1.json").read_text(encoding="utf-8"))
        self.assertIs(round_one_spec["style"]["rasterize_contours"], True)
        self.assertNotIn("tight_layout", round_one_spec)

    def test_sparse_canvas_uses_composer_layout_keys(self) -> None:
        _write_outputs(self.out_dir)
        calls: list[list[str]] = []
        first = {
            "verdict": "revise",
            "findings": [{"code": "layout.sparse-canvas", "severity": "major"}],
            "patch_ops": [
                {"path": "layout.wspace", "value": 0.02},
                {"path": "layout.hspace", "value": 0.02},
            ],
        }
        second = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        with patch.object(fp.subprocess, "run", side_effect=_fake_runner(calls)), patch.object(
            fp, "critique_figure", side_effect=[first, second]
        ):
            result = fp.compose_publication_figure(
                spec=_base_spec(layout={"rows": 1, "cols": 1}), out_dir=str(self.out_dir), max_autofix=2
            )

        self.assertEqual(len(result["rounds"]), 2)
        layout = result["final_spec"]["layout"]
        self.assertEqual(layout["wspace"], 0.02)
        self.assertEqual(layout["hspace"], 0.02)
        self.assertEqual(layout["rows"], 1)
        self.assertEqual(layout["cols"], 1)
        self.assertNotIn("tight_layout", result["final_spec"])

    def test_journal_alias_table_maps_to_valid_cli_choices(self) -> None:
        expected = {
            "nature_single",
            "nature_double",
            "science_single",
            "science_double",
            "elsevier_single",
            "elsevier_1_5",
            "elsevier_double",
            "asme_single",
            "asme_double",
            "thesis_cn",
        }
        self.assertEqual(set(fp.JOURNAL_TO_AUDIT_ARGS), expected)
        for alias, (publisher, column) in fp.JOURNAL_TO_AUDIT_ARGS.items():
            with self.subTest(alias=alias):
                self.assertIn(publisher, journal_figure_audit.PUBLISHER_SPECS)
                self.assertIn(f"{column}_mm", journal_figure_audit.PUBLISHER_SPECS[publisher])
                self.assertIn(fp.JOURNAL_TO_PRESET[alias], fp.JOURNAL_PRESETS)

    def test_unknown_journal_returns_invalid_arguments(self) -> None:
        result = fp.compose_publication_figure(
            spec=_base_spec(), out_dir=str(self.out_dir), journal="nature_triple"
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "invalid_arguments")
        self.assertIn("nature_double", result["allowed_journals"])
        self.assertFalse(self.out_dir.exists())

    def test_journal_audit_failure_is_recorded_not_swallowed(self) -> None:
        _write_outputs(self.out_dir)
        calls: list[list[str]] = []
        recommend = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        runner = _fake_runner(calls, audit_returncode=3, audit_stderr="audit exploded")
        with patch.object(fp.subprocess, "run", side_effect=runner), patch.object(
            fp, "critique_figure", return_value=recommend
        ):
            result = fp.compose_publication_figure(
                spec=_base_spec(), out_dir=str(self.out_dir), journal="nature_double", max_autofix=0
            )

        round_info = result["rounds"][0]
        self.assertEqual(round_info["journal_audit_rc"], 3)
        self.assertIn("code 3", round_info["journal_audit_error"])
        self.assertIn("audit exploded", round_info["stderr_tail"])
        self.assertEqual(result["journal_audit_errors"][0]["round"], 0)

    def test_acceptance_run_dir_reports_checklist_status(self) -> None:
        _write_outputs(self.out_dir)
        run_dir = self.root / "suite"
        (run_dir / "figures").mkdir(parents=True)
        (run_dir / "qa").mkdir()
        recipe = {"fig_id": "fig01", "archetype": "validation_xy", "panels": [{"kind": "visual"}],
                  "output": "fig01.png"}
        recipe_path = run_dir / "figures" / "recipe_fig01.json"
        recipe_path.write_text(json.dumps(recipe), encoding="utf-8")
        (run_dir / "figures" / "fig01.png").write_bytes(b"fake-figure")
        items = {item: True for item in figure_acceptance.required_items("validation_xy")}
        acceptance = {
            "figures": {
                "fig01": {
                    "archetype": "validation_xy",
                    "inspection_method": "operator-visual",
                    "panels_reviewed": 1,
                    "items": items,
                    "review_subject": figure_acceptance.build_review_subject(
                        recipe, recipe_path, run_revision="legacy"
                    ),
                }
            }
        }
        (run_dir / "qa" / "acceptance.json").write_text(json.dumps(acceptance), encoding="utf-8")

        real_run = subprocess.run
        calls: list[list[str]] = []
        runner = _fake_runner(calls, delegate=real_run)
        recommend = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        with patch.object(fp.subprocess, "run", side_effect=runner), patch.object(
            fp, "critique_figure", return_value=recommend
        ):
            result = fp.compose_publication_figure(
                spec=_base_spec(),
                out_dir=str(self.out_dir),
                journal="nature_double",
                max_autofix=0,
                acceptance_run_dir=str(run_dir),
            )

        status = result["acceptance_status"]
        self.assertTrue(status["submission_ready"], status)
        self.assertEqual(status["problems"], [])
        self.assertIn("fig01", status["figures"])

    def test_acceptance_run_dir_also_runs_figure_qc(self) -> None:
        _write_outputs(self.out_dir)
        run_dir = self.root / "suite-qc"
        figures = run_dir / "results" / "v1" / "figures"
        qa = run_dir / ".evidence" / "v1" / "qa"
        figures.mkdir(parents=True)
        qa.mkdir(parents=True)
        (figures / "fig01.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (run_dir / ".evidence" / "outputs.json").write_text(
            json.dumps(
                {
                    "figures": [
                        {
                            "path": "results/v1/figures/fig01.png",
                            "kind": "mesh",
                            "selection": "wall",
                            "view": "isometric",
                            "source_data": "case/source.cas.h5",
                            "receipt": {},
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        recipe = {"fig_id": "fig01", "archetype": "validation_xy", "panels": [{"kind": "visual"}],
                  "output": "fig01.png"}
        recipe_path = figures / "recipe_fig01.json"
        recipe_path.write_text(json.dumps(recipe), encoding="utf-8")
        items = {item: True for item in figure_acceptance.required_items("validation_xy")}
        (qa / "acceptance.json").write_text(
            json.dumps(
                {
                    "figures": {
                        "fig01": {
                            "archetype": "validation_xy",
                            "inspection_method": "operator-visual",
                            "panels_reviewed": 1,
                            "items": items,
                            "review_subject": figure_acceptance.build_review_subject(
                                recipe, recipe_path, run_revision="v1"
                            ),
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        real_run = subprocess.run
        calls: list[list[str]] = []
        runner = _fake_runner(calls, delegate=real_run)
        recommend = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        with patch.object(fp.subprocess, "run", side_effect=runner), patch.object(
            fp, "critique_figure", return_value=recommend
        ):
            result = fp.compose_publication_figure(
                spec=_base_spec(),
                out_dir=str(self.out_dir),
                journal="nature_double",
                max_autofix=0,
                acceptance_run_dir=str(run_dir),
            )
        self.assertEqual(result["figure_qc_status"]["status"], "EVIDENCE-COMPLETE", result["figure_qc_status"])
        self.assertTrue(result["acceptance_status"]["submission_ready"])
        self.assertTrue(result["submission_ready"])

    def test_composer_allocates_v2_for_run_owned_rerender(self) -> None:
        run_dir = self.root / "run"
        init_run(run_dir, mode="post-only", decision="composer auto version")
        out_dir = run_dir / "results" / "v1" / "figures"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "old.png").write_bytes(b"old")
        calls: list[list[str]] = []
        runner = _fake_runner(calls)
        recommend = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        with patch.object(fp.subprocess, "run", side_effect=runner), patch.object(
            fp, "critique_figure", return_value=recommend
        ):
            result = fp.compose_publication_figure(
                spec=_base_spec(), out_dir=str(out_dir), journal="nature_double", max_autofix=0
            )
        self.assertEqual(result["result_version"], "v2")
        self.assertEqual(Path(result["out_dir"]), run_dir / "results" / "v2" / "figures")
        self.assertEqual((out_dir / "old.png").read_bytes(), b"old")
        current = json.loads((run_dir / ".evidence" / "current.json").read_text(encoding="utf-8"))
        self.assertEqual(current["result_version"], "v2")
        self.assertEqual(current["signoff_status"], "pending-signoff")

    def test_missing_acceptance_run_dir_is_reported(self) -> None:
        _write_outputs(self.out_dir)
        calls: list[list[str]] = []
        recommend = {"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []}
        with patch.object(fp.subprocess, "run", side_effect=_fake_runner(calls)), patch.object(
            fp, "critique_figure", return_value=recommend
        ):
            result = fp.compose_publication_figure(
                spec=_base_spec(),
                out_dir=str(self.out_dir),
                journal="nature_double",
                max_autofix=0,
                acceptance_run_dir=str(self.root / "missing-suite"),
            )
        self.assertFalse(result["acceptance_status"]["submission_ready"])
        self.assertIn("does not exist", result["acceptance_status"]["error"])


if __name__ == "__main__":
    unittest.main()
