"""ChildRunner seam lets figure_pipeline tests run without patching subprocess."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (str(SRC), str(ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from omp_platform import figure_pipeline as fp  # noqa: E402


class _Runner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def run(self, command: list[str], *, timeout: int, label: str) -> fp.ChildResult:
        self.calls.append((label, list(command)))
        if label == "journal_figure_audit":
            out = command[command.index("--out") + 1]
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            Path(out).write_text(
                json.dumps({"status": "EVIDENCE-COMPLETE", "overall_status": "EVIDENCE-COMPLETE"}),
                encoding="utf-8",
            )
            return fp.ChildResult(0, "{}", "")
        return fp.ChildResult(0, "", "")


class FigureChildRunnerTests(unittest.TestCase):
    def test_injected_runner_drives_compose_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out_dir = Path(directory) / "out"
            out_dir.mkdir()
            (out_dir / "figure.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
            (out_dir / "figure.pdf").write_bytes(b"%PDF-1.4 fake")
            runner = _Runner()
            spec = {
                "output": "figure.png",
                "panels": [{"kind": "visual"}],
                "dpi": 300,
            }
            with patch.object(
                fp,
                "critique_figure",
                return_value={"verdict": "recommend-evidence-complete", "findings": [], "patch_ops": []},
            ):
                result = fp.compose_publication_figure(
                    spec=spec,
                    out_dir=str(out_dir),
                    journal="nature_double",
                    max_autofix=0,
                    runner=runner,
                )
            self.assertEqual(result["status"], "ok", result)
            labels = [label for label, _command in runner.calls]
            self.assertIn("figure_composer", labels)
            self.assertIn("journal_figure_audit", labels)


if __name__ == "__main__":
    unittest.main()
