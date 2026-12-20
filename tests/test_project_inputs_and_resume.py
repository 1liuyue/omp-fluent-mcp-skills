"""Offline tests for project_inputs.resolve_case_pair and GuardedFluentRun.resume_variant."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "packages" / "omp-fluent-mcp" / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from omp_platform.guarded_run import GuardedFluentRun
from omp_platform.project_inputs import resolve_case_pair


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ProjectInputsAndResumeTests(unittest.TestCase):
    def _make_project(self, root: Path) -> tuple[Path, Path, Path]:
        inputs = root / "inputs"
        inputs.mkdir(parents=True, exist_ok=True)
        cas = inputs / "base.cas.h5"
        dat = inputs / "base.dat.h5"
        cas.write_bytes(b"case-bytes")
        dat.write_bytes(b"data-bytes")
        manifest = {
            "project_id": "demo",
            "inputs": [
                {
                    "id": "base-cas",
                    "pair_id": "baseline",
                    "role": "case",
                    "path": "inputs/base.cas.h5",
                    "sha256": _sha256(cas),
                    "read_only": True,
                },
                {
                    "id": "base-dat",
                    "pair_id": "baseline",
                    "role": "data",
                    "path": "inputs/base.dat.h5",
                    "sha256": _sha256(dat),
                    "read_only": True,
                },
            ],
        }
        (root / "project.json").write_text(json.dumps(manifest), encoding="utf-8")
        return root, cas, dat

    def test_resolve_case_pair_verifies_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj, cas, dat = self._make_project(Path(td))
            pair = resolve_case_pair(proj, "baseline")
            self.assertEqual(Path(pair["case"]["path"]), cas.resolve())
            self.assertEqual(Path(pair["data"]["path"]), dat.resolve())
            cas.write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                resolve_case_pair(proj, "baseline")

    def test_resume_variant_routes_through_load_set_and_iterate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj, cas, _ = self._make_project(Path(td))
            guard = GuardedFluentRun.__new__(GuardedFluentRun)
            calls: list[str] = []
            with mock.patch.object(
                guard, "load_case_data", side_effect=lambda p, **kw: (calls.append(f"load:{Path(p).name}"), {"ok": True})[1]
            ), mock.patch.object(
                guard, "set_and_readback", side_effect=lambda n, v, **kw: (calls.append(f"set:{kw['target']}={v}"), v)[1]
            ), mock.patch.object(
                guard, "iterate", side_effect=lambda n: (calls.append(f"iter:{n}"), [{"iter": i} for i in range(n)])[1]
            ):
                res = guard.resume_variant(
                    proj,
                    "baseline",
                    node=object(),
                    value=0.25,
                    target="urf.p",
                    reason="single variable test",
                    iter_count=5,
                )
            self.assertEqual(calls, [f"load:{cas.name}", "set:urf.p=0.25", "iter:5"])
            self.assertEqual(res["after"], 0.25)
            self.assertEqual(res["iterations"], 5)


if __name__ == "__main__":
    unittest.main()
