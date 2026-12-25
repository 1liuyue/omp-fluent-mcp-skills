"""v16 unit tests: Phase 1 universal ingest/pitfalls, Phase 2 Named Expressions & FixedPointCoupler, Phase 3 unified GCI & CLI."""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.convergence import FixedPointCoupler
from omp_platform.physics.scales import classify_gci_sequence, evaluate_gci_iteration_pairs
from omp_platform.store import audit_run_integrity, ingest_external_run
from omp_platform.tx.regional_spec import NamedExpression
from pyfluent_mcp_compat.regional_qualification import thermal_scope
from pyfluent_mcp_compat.universal import cold_reopen_check, native_mesh_check


class Phase1UniversalCoreTests(unittest.TestCase):
    def test_ingest_external_run_builds_auditable_run_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cas = root / "d0_base_dx0.25.cas.h5"
            dat = root / "d0_base_dx0.25.dat.h5"
            trn = root / "custom.trn"
            cas.write_bytes(b"fake-hdf5-case-bytes")
            dat.write_bytes(b"fake-hdf5-data-bytes")
            trn.write_text(
                "  iter  continuity  x-velocity      energy     time/iter\n"
                "     1  1.0000e-01  5.0000e-02  1.0000e-04  0:00:01    1\n"
                "     2  1.0000e-04  2.0000e-05  1.0000e-08  0:00:00    0\n",
                encoding="utf-8",
            )
            run_dir = root / "ingested-run"
            res = ingest_external_run(run_dir, cas_path=cas, dat_path=dat, trn_path=trn, producer="custom-pyfluent")
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "ok")
            self.assertEqual(len(res["artifacts"]), 3)
            self.assertEqual(res["artifacts"][0]["rel_path"], "solve/final/final.cas.h5")
            self.assertEqual(res["artifacts"][1]["rel_path"], "solve/final/final.dat.h5")
            self.assertEqual(res["transcript_summary"]["residual_row_count"], 2)
            self.assertEqual(res["transcript_summary"]["last_coupled_residuals"]["iter"], 2)
            self.assertTrue(audit_run_integrity(run_dir)["ok"])

            # CLI dispatch smoke test
            rc = cli_main([
                "ingest-run", str(root / "ingested-cli"),
                "--cas", str(cas),
                "--dat", str(dat),
                "--trn", str(trn),
            ])
            self.assertEqual(rc, 0)
            self.assertTrue(audit_run_integrity(root / "ingested-cli")["ok"])

    def test_universal_mesh_and_reopen_validate_inputs(self):
        with self.assertRaises(FileNotFoundError):
            native_mesh_check("/nonexistent/mesh.msh", dimension=2)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.cas.h5"
            p.write_bytes(b"x")
            with self.assertRaises(ValueError):
                native_mesh_check(p, dimension=4)
            with self.assertRaises(ValueError):
                cold_reopen_check(p, p, iterations=0)


class Phase2UniversalPrimitivesTests(unittest.TestCase):
    def test_named_expression_accepts_valid_and_rejects_injection(self):
        ok = NamedExpression(definition="IF(Position.x > 0.002 [m], 1000 [W m^-3], 0 [W m^-3])")
        self.assertIn("Position.x", ok.definition)

        for bad in (
            "1000; rm -rf /",
            "__import__('os').system('calc')",
            "(rp-var-define 'x 1)",
            "IF(Position.x > 0, 1, 0",
            "1000 [W m^-3",
            "1000 `whoami`",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                NamedExpression(definition=bad)

    def test_thermal_scope_includes_named_expressions(self):
        base_spec = {
            "execution": "regional_solve",
            "source": {"dimension": 2, "planar_depth_m": 1.0},
            "physics": {"solver": "pressure-based", "energy": True, "turbulence": "laminar"},
            "regions": {"f": {"kind": "fluid", "material": "w"}},
            "materials": {"w": {"kind": "fluid", "density_kg_m3": 1000.0}},
            "interfaces": {},
            "interface_bindings": {},
            "boundaries": {"in": {"kind": "velocity-inlet", "region": "f"}},
            "sources": {},
            "tolerances": {"mass_balance_rel_tol": 1e-3},
            "solution": {"initialization": "hybrid", "stages": [{}]},
        }
        s1 = thermal_scope(base_spec, "quad")
        s2 = thermal_scope({**base_spec, "named_expressions": {"q_box": {"definition": "100 [W m^-3]"}}}, "quad")
        self.assertNotIn("named_expressions", s1)
        self.assertEqual(s2["named_expressions"], ["q_box"])

    def test_fixed_point_coupler_converges_and_enforces_bounds(self):
        # Solve x = cos(x) (~0.7390851332) with Aitken dynamic relaxation
        coupler = FixedPointCoupler(rel_tol=1e-6, abs_tol=1e-7, max_iterations=25, relaxation=0.5, aitken=True, bounds=(0.0, 2.0))
        res = coupler.solve(0.5, math.cos)
        self.assertTrue(res["converged"])
        self.assertAlmostEqual(res["final_value"], 0.7390851332, places=5)

        # Fail-closed on NaN and out-of-bounds
        with self.assertRaisesRegex(ValueError, "nonfinite_fixed_point_value"):
            coupler.solve(0.5, lambda _: float("nan"))
        with self.assertRaisesRegex(ValueError, "fixed_point_out_of_bounds"):
            coupler.solve(0.5, lambda _: 5.0)


class Phase3UnifiedGciTests(unittest.TestCase):
    def test_classify_gci_sequence_and_iteration_pairs(self):
        self.assertEqual(classify_gci_sequence(12.0, 11.0, 10.75), "monotone")
        self.assertEqual(classify_gci_sequence(10.0, 11.0, 10.5), "oscillatory")
        self.assertEqual(classify_gci_sequence(10.0, 11.0, 9.0), "oscillatory_divergent")
        self.assertEqual(classify_gci_sequence(10.0, 11.0, 13.0), "divergent")
        self.assertEqual(classify_gci_sequence(10.0, 10.0, 10.0), "indeterminate")

        pairs = evaluate_gci_iteration_pairs([12.0, 11.0, 10.75], [0.01, 0.01, 0.01], 0.25, index_key="pair", allowed_key="allowed_change")
        self.assertEqual(len(pairs), 2)
        self.assertTrue(all(p["resolved"] for p in pairs))
        self.assertEqual(pairs[0]["pair"], [0, 1])


if __name__ == "__main__":
    unittest.main()
