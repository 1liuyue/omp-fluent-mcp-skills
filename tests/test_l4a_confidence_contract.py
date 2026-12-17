from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from omp_platform.field_validation import validate_field_vs_cfd
from omp_platform.gci_sensitivity import compute_gci
from omp_platform.l4a_artifacts import build_l4a_gate_plan
from omp_platform.yplus_audit import audit_yplus_arrays


def _csv(path: Path, xs: list[float], ys: list[float]) -> None:
    path.write_text(
        "x,v\n" + "".join(f"{x},{y}\n" for x, y in zip(xs, ys)),
        encoding="utf-8",
    )


class TestL4aConfidenceContract(unittest.TestCase):
    def test_validation_reports_r2_only_above_one_half(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            measured = Path(tmp) / "measured.csv"
            cfd = Path(tmp) / "cfd.csv"
            _csv(measured, [0, 1, 2], [10.0, 10.1, 10.2])
            _csv(cfd, [0, 1, 2], [10.05, 10.05, 10.05])
            result = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                coord_col="x",
                max_loa_pct=10.0,
            )
        self.assertIsNone(result["metrics"]["r_squared"])
        self.assertEqual(result["status"], "WARN")
        self.assertEqual(result["confidence"]["level"], "LOW")
        self.assertNotIn("confidence", result["status"].lower())
        self.assertNotIn("confidence", " ".join(result["warnings"]).lower())

    def test_validation_requires_explicit_loa_limit_for_method_agreement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            measured = Path(tmp) / "measured.csv"
            cfd = Path(tmp) / "cfd.csv"
            _csv(measured, [0, 1, 2], [10.0, 20.0, 30.0])
            _csv(cfd, [0, 1, 2], [10.1, 20.1, 30.1])
            result = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                coord_col="x",
            )
        self.assertEqual(result["method_agreement"], "NOT_EVALUATED")
        self.assertEqual(result["confidence"]["level"], "MEDIUM")
        self.assertIsNotNone(result["metrics"]["loa_lower"])
        self.assertIsNotNone(result["metrics"]["loa_upper"])

    def test_validation_can_reach_high_only_with_r2_and_loa(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            measured = Path(tmp) / "measured.csv"
            cfd = Path(tmp) / "cfd.csv"
            _csv(measured, [0, 1, 2], [10.0, 20.0, 30.0])
            _csv(cfd, [0, 1, 2], [10.1, 20.1, 30.1])
            result = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                coord_col="x",
                max_loa_pct=1.0,
            )
        self.assertGreater(result["metrics"]["r_squared"], 0.5)
        self.assertEqual(result["method_agreement"], "WITHIN_LIMIT")
        self.assertEqual(result["confidence"]["level"], "HIGH")

    def test_gci_out_of_range_order_is_sensitivity_only(self) -> None:
        result = compute_gci(
            n_fine=18000,
            n_medium=8000,
            n_coarse=4500,
            phi_fine=10.0,
            phi_medium=9.0,
            phi_coarse=1.0,
            dim=2,
        )
        self.assertEqual(result["status"], "WARN")
        self.assertIsNone(result["apparent_order_p"])
        self.assertIsNone(result["gci_fine_21_pct"])
        self.assertTrue(result["sensitivity_only"])
        self.assertEqual(result["confidence"]["level"], "LOW")
        self.assertGreater(result["sensitivity"]["raw_apparent_order_p"], 2.0)
        self.assertEqual(result["max_gci_fine_pct_threshold"], 2.0)
        self.assertNotIn("confidence", result["status"].lower())
        self.assertNotIn("confidence", " ".join(result["warnings"]).lower())

    def test_yplus_bands_are_disjoint_and_sum_to_total_area(self) -> None:
        result = audit_yplus_arrays(
            [0.5, 1.0, 1.5, 5.0, 5.5, 29.9, 30.0, 300.0, 300.1],
            face_areas=[1.0] * 9,
            wall_treatment="standard-wall-fn",
        )
        bands = result["area_fraction_pct"]
        self.assertEqual(
            set(bands),
            {"viscous_le_1", "near_wall_1_to_5", "buffer_5_to_30", "log_law_30_to_300", "coarse_gt_300"},
        )
        self.assertAlmostEqual(sum(bands.values()), 100.0, places=1)
        self.assertAlmostEqual(result["compatibility_metrics"]["resolved_le_5"], 44.44, places=1)
        self.assertAlmostEqual(result["compatibility_metrics"]["buffer_1_to_30"], 44.44, places=1)

    def test_low_evidence_warn_artifact_cannot_close_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            derived = run_dir / "derived"
            derived.mkdir()
            (derived / "l4a_gci.json").write_text(
                json.dumps({"status": "WARN", "confidence": {"level": "LOW"}, "sensitivity_only": True}),
                encoding="utf-8",
            )
            plan = build_l4a_gate_plan(run_dir)
        self.assertEqual(plan["grid_independence"]["verdict"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
