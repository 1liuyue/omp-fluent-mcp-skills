"""One preflight resolution seam: presence, blockers, accepted gates, fail-closed."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (str(SRC), str(ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.gate_evaluator import (  # noqa: E402
    PREFLIGHT_BUNDLE_REL,
    preflight_resolution,
)


class PreflightResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = Path(self._tmp.name) / "run"
        init_run(
            self.run_dir,
            mode="setup",
            decision="preflight resolution test",
            deliverables=["report"],
            time_model="steady",
        )
        self.store = RunArtifactStore(self.run_dir)

    def test_missing_bundle_is_not_present(self) -> None:
        resolution = preflight_resolution(self.run_dir)
        self.assertFalse(resolution["present"])
        self.assertEqual(resolution["blockers"], [])
        self.assertEqual(resolution["unresolved_blockers"], [])

    def test_blockers_are_split_by_accepted_gate(self) -> None:
        self.store.write_json("gates.json", {"gates": [{"name": "mesh", "verdict": "FAIL-ACCEPTED"}]})
        self.store.write_json(
            PREFLIGHT_BUNDLE_REL,
            {
                "overall_status": "FAIL",
                "blockers": [
                    {"gate": "mesh", "message": "accepted mesh deviation"},
                    {"gate": "baseline_audit", "message": "missing baseline"},
                ],
            },
        )
        resolution = preflight_resolution(self.run_dir)
        self.assertTrue(resolution["present"])
        self.assertEqual(resolution["overall_status"], "FAIL")
        self.assertEqual(resolution["accepted_gates"], ["mesh"])
        self.assertEqual(set(resolution["by_gate"]), {"mesh", "baseline_audit"})
        self.assertEqual(
            [blocker["gate"] for blocker in resolution["unresolved_blockers"]],
            ["baseline_audit"],
        )

    def test_corrupt_bundle_fails_closed_as_input_blocker(self) -> None:
        self.store.path_for(PREFLIGHT_BUNDLE_REL).write_text("{not json", encoding="utf-8")
        resolution = preflight_resolution(self.run_dir)
        self.assertTrue(resolution["present"])
        self.assertEqual(resolution["overall_status"], "FAIL")
        self.assertEqual(len(resolution["unresolved_blockers"]), 1)
        self.assertEqual(resolution["unresolved_blockers"][0]["gate"], "inputs")


if __name__ == "__main__":
    unittest.main()
