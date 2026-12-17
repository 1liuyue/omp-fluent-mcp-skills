"""Mesh and wall-resolution PASS require a complete readback, not a size limit."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "packages" / "omp-fluent-mcp" / "src"
sys.path.insert(0, str(SCRIPTS))

from omp_platform.checks.gate_table import default_contract  # noqa: E402
from omp_platform.checks.validate_run import Validator  # noqa: E402


def _mesh():
    return {
        "local_sizing": True,
        "controls": [
            {
                "name": "outlet-face",
                "zones": ["outlet"],
                "size": 0.05,
                "units": "m",
                "growth": 1.2,
            }
        ],
        "absent_controls": [
            {"name": "tracer-port", "reason": "zone is not in the geometry"}
        ],
        "boundary_layer": {
            "layers": 3,
            "first_layer_basis": "aspect-ratio",
            "stair_step_locations": 1,
        },
        "quality": {
            "metric": "orthogonal-quality",
            "minimum": 0.3,
            "limit_source": "predeclared solver limit",
        },
    }


def _wall():
    return {
        "treatment": "standard-wall-fn",
        "metric": "y-plus",
        "range_source": "run.json criterion wall-range",
        "zones": [
            {
                "name": "wall-01",
                "min": 20.0,
                "area_weighted": 40.0,
                "max": 80.0,
                "area": 10.0,
                "area_units": "m^2",
                "covered": True,
            },
            {
                "name": "wall-02",
                "min": 5.0,
                "area_weighted": 12.0,
                "max": 30.0,
                "area": 4.0,
                "area_units": "m^2",
                "covered": False,
            },
        ],
        "stair_step_zones": ["wall-02"],
        "coverage": {"covered_area": 10.0, "total_area": 14.0},
    }


def _codes(mesh=None, wall=None, check="both"):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "derived").mkdir()
        if mesh is not None:
            (root / "derived" / "mesh.json").write_text(
                json.dumps(mesh), encoding="utf-8"
            )
        if wall is not None:
            (root / "derived" / "wall_resolution.json").write_text(
                json.dumps(wall), encoding="utf-8"
            )
        validator = Validator(root, default_contract())
        if check in {"both", "mesh"}:
            validator._check_mesh_pass(
                "gates.json:mesh", ["derived/mesh.json"]
            )
        if check in {"both", "wall"}:
            validator._check_wall_resolution_pass(
                "gates.json:wall_resolution", ["derived/wall_resolution.json"]
            )
        return [finding.code for finding in validator.findings]


class MeshEvidenceContractTests(unittest.TestCase):
    def test_a_complete_readback_passes_without_judging_the_sizes(self):
        self.assertEqual(_codes(_mesh(), _wall()), [])

    def test_local_sizing_cannot_pass_with_no_controls(self):
        mesh = _mesh()
        mesh["controls"] = []
        self.assertIn("mesh.record", _codes(mesh, check="mesh"))

    def test_an_absent_control_needs_a_reason(self):
        mesh = _mesh()
        mesh["absent_controls"] = [{"name": "tracer-port"}]
        self.assertIn("mesh.absent", _codes(mesh, check="mesh"))

    def test_wall_resolution_cannot_pass_without_a_zone(self):
        wall = _wall()
        wall["zones"] = []
        wall["coverage"] = {"covered_area": 0.0, "total_area": 1.0}
        self.assertIn("wall.zones", _codes(wall=wall, check="wall"))

    def test_a_stair_step_zone_is_not_covered_wall(self):
        wall = _wall()
        wall["zones"][1]["covered"] = True
        wall["coverage"]["covered_area"] = 14.0
        self.assertIn("wall.coverage", _codes(wall=wall, check="wall"))


if __name__ == "__main__":
    unittest.main()
