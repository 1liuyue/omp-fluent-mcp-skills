"""Phase 1A regressions: alignment, coverage, duplicates, near-zero, projection."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "packages" / "omp-fluent-mcp" / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.field_validation import validate_field_vs_cfd  # noqa: E402


def _write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    lines = [",".join(header)] + [",".join(str(v) for v in row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class FieldCoverageTests(unittest.TestCase):
    def test_partial_coverage_never_reaches_evidence_complete_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["id", "v"], [[1, 10.0], [2, 20.0], [3, 30.0], [4, 40.0]])
            _write_csv(cfd, ["id", "v"], [[1, 10.0], [2, 20.0]])
            result = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v", id_col="id"
            )
            self.assertNotEqual(result["status"], "EVIDENCE-COMPLETE")
            self.assertEqual(result["coverage"]["planned_points"], 4)
            self.assertEqual(result["coverage"]["matched_points"], 2)
            self.assertEqual(result["coverage"]["coverage_pct"], 50.0)
            self.assertEqual(result["coverage"]["missing_in_cfd"], ["3", "4"])

            declared = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                min_coverage_pct=50.0,
            )
            self.assertTrue(declared["coverage"]["meets_requirement"])
            self.assertEqual(declared["coverage"]["missing_in_cfd"], ["3", "4"])
            self.assertEqual(declared["thresholds"]["min_coverage_pct"], 50.0)
            self.assertEqual(declared["status"], "EVIDENCE-COMPLETE")

    def test_planned_ids_missing_from_both_tables_are_named(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["id", "v"], [["inner", 4.0]])
            _write_csv(cfd, ["id", "v"], [["inner", 4.0]])
            result = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                planned_ids=["inner", "outer"],
                planned_weights={"inner": 0.25, "outer": 0.75},
            )
            coverage = result["coverage"]
            self.assertEqual(coverage["planned_points"], 2)
            self.assertEqual(coverage["matched_points"], 1)
            self.assertEqual(coverage["coverage_pct"], 50.0)
            self.assertEqual(coverage["area_coverage_pct"], 25.0)
            self.assertIn("outer", coverage["missing_in_cfd"])
            self.assertIn("outer", coverage["missing_in_measured"])
            self.assertFalse(coverage["meets_requirement"])
            self.assertNotEqual(result["status"], "EVIDENCE-COMPLETE")

    def test_demo04_ring_areas_and_area_weighted_mean(self) -> None:
        # Demo 04 rings: inner [0, 0.25] = 25% area, outer [0.25, 0.5] = 75% area;
        # axial speeds 4 and 2 m/s give area-weighted mean 2.5 m/s.
        weights = {"inner": 0.25, "outer": 0.75}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["id", "v"], [["inner", 4.0], ["outer", 2.0]])
            _write_csv(cfd, ["id", "v"], [["inner", 4.0], ["outer", 2.0]])
            complete = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                planned_ids=["inner", "outer"],
                planned_weights=weights,
            )
            self.assertEqual(complete["status"], "EVIDENCE-COMPLETE")
            self.assertEqual(complete["coverage"]["coverage_pct"], 100.0)
            self.assertEqual(complete["coverage"]["area_coverage_pct"], 100.0)
            weighted = sum(
                point["measured"] * weights[point["label"]] for point in complete["points"]
            )
            self.assertAlmostEqual(weighted, 2.5)

            # Only CFD misses the outer ring.
            cfd_only_inner = root / "c_inner.csv"
            _write_csv(cfd_only_inner, ["id", "v"], [["inner", 4.0]])
            outer_missing = validate_field_vs_cfd(
                measured_csv=measured,
                cfd_csv=cfd_only_inner,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                planned_ids=["inner", "outer"],
                planned_weights=weights,
            )
            self.assertEqual(outer_missing["coverage"]["matched_points"], 1)
            self.assertEqual(outer_missing["coverage"]["coverage_pct"], 50.0)
            self.assertEqual(outer_missing["coverage"]["area_coverage_pct"], 25.0)
            self.assertEqual(outer_missing["coverage"]["missing_in_cfd"], ["outer"])
            self.assertNotEqual(outer_missing["status"], "EVIDENCE-COMPLETE")
            self.assertTrue(any("outer" in warning for warning in outer_missing["warnings"]))

            # Both tables miss the outer ring; planned set keeps the denominator.
            measured_inner = root / "m_inner.csv"
            cfd_inner = root / "c_inner2.csv"
            _write_csv(measured_inner, ["id", "v"], [["inner", 4.0]])
            _write_csv(cfd_inner, ["id", "v"], [["inner", 4.0]])
            both_missing = validate_field_vs_cfd(
                measured_csv=measured_inner,
                cfd_csv=cfd_inner,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                planned_ids=["inner", "outer"],
                planned_weights=weights,
            )
            self.assertEqual(both_missing["coverage"]["coverage_pct"], 50.0)
            self.assertEqual(both_missing["coverage"]["area_coverage_pct"], 25.0)
            self.assertIn("outer", both_missing["coverage"]["missing_in_measured"])
            self.assertNotEqual(both_missing["status"], "EVIDENCE-COMPLETE")

            # Only the inner ring is missing -> outer ring = 75% planned area.
            _write_csv(cfd_inner, ["id", "v"], [["outer", 2.0]])
            _write_csv(measured_inner, ["id", "v"], [["inner", 4.0], ["outer", 2.0]])
            inner_missing = validate_field_vs_cfd(
                measured_csv=measured_inner,
                cfd_csv=cfd_inner,
                measured_col="v",
                cfd_col="v",
                id_col="id",
                planned_ids=["inner", "outer"],
                planned_weights=weights,
            )
            self.assertEqual(inner_missing["coverage"]["matched_points"], 1)
            self.assertEqual(inner_missing["coverage"]["area_coverage_pct"], 75.0)
            self.assertEqual(inner_missing["coverage"]["missing_in_cfd"], ["inner"])
            self.assertNotEqual(inner_missing["status"], "EVIDENCE-COMPLETE")

    def test_duplicate_ids_default_error_and_explicit_policies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["id", "v"], [[1, 10.0], [2, 20.0]])
            _write_csv(cfd, ["id", "v"], [[1, 10.0], [1, 999.0], [2, 20.0]])
            with self.assertRaises(ValueError):
                validate_field_vs_cfd(
                    measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v",
                    id_col="id", max_mape_pct=1e9, warn_mape_pct=1e9,
                )
            mean_result = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v",
                id_col="id", duplicate_policy="mean", max_mape_pct=1e9, warn_mape_pct=1e9,
            )
            self.assertEqual(mean_result["points"][0]["cfd"], 504.5)
            self.assertEqual(mean_result["coverage"]["duplicate_ids"]["cfd"], {"1": 2})

    def test_row_pairing_requires_explicit_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["v"], [[1.0], [2.0], [3.0], [4.0]])
            _write_csv(cfd, ["v"], [[1.0], [2.0]])
            with self.assertRaises(ValueError):
                validate_field_vs_cfd(
                    measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v"
                )
            preview = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v",
                max_mape_pct=100, warn_mape_pct=100, preview=True,
            )
            self.assertEqual(preview["coverage"]["pairing_mode"], "row_preview")
            self.assertFalse(preview["coverage"]["meets_requirement"])
            self.assertNotEqual(preview["status"], "EVIDENCE-COMPLETE")

    def test_coordinate_duplicate_conflict_and_sorted_interpolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["x", "v"], [[0.5, 6.0], [1.5, 8.0]])
            # Unsorted, duplicate identical coordinate pair is fine.
            _write_csv(cfd, ["x", "v"], [[2.0, 9.0], [1.0, 7.0], [1.0, 7.0], [0.0, 5.0]])
            result = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v", coord_col="x"
            )
            self.assertEqual(result["status"], "EVIDENCE-COMPLETE")
            self.assertEqual([p["cfd"] for p in result["points"]], [6.0, 8.0])
            self.assertEqual(result["coverage"]["coverage_pct"], 100.0)

            conflicting = root / "conflict.csv"
            _write_csv(conflicting, ["x", "v"], [[0.0, 5.0], [1.0, 7.0], [1.0, 9.0], [2.0, 9.0]])
            with self.assertRaises(ValueError):
                validate_field_vs_cfd(
                    measured_csv=measured, cfd_csv=conflicting, measured_col="v",
                    cfd_col="v", coord_col="x",
                )

    def test_near_zero_absolute_tolerance_and_reference_scale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["id", "v"], [[1, 0.0], [2, 0.0]])
            _write_csv(cfd, ["id", "v"], [[1, 1e-6], [2, 1e-6]])
            passed = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v",
                id_col="id", abs_tol=1e-5,
            )
            self.assertNotEqual(passed["status"], "FAIL")
            self.assertTrue(passed["metrics"]["near_zero_ok"])
            self.assertIsNone(passed["metrics"]["mape_pct"])
            self.assertTrue(all(point["rel_err_pct"] is None for point in passed["points"]))
            self.assertEqual(passed["thresholds"]["abs_tol"], 1e-5)

            failed = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v",
                id_col="id", abs_tol=1e-7,
            )
            self.assertEqual(failed["status"], "FAIL")
            self.assertEqual(failed["rollback_target"], "L0")

            scaled = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v",
                id_col="id", reference_scale=0.01,
            )
            self.assertAlmostEqual(scaled["metrics"]["mape_pct"], 0.01, delta=1e-6)
            self.assertNotEqual(scaled["status"], "FAIL")

    def test_non_finite_and_out_of_bounds_and_receipt_projection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["x", "v"], [[-0.1, 9.0], [0.5, 12.0], [1.2, 9.0]])
            _write_csv(cfd, ["x", "v"], [[0.0, 8.8], [0.5, 12.1], [1.0, 8.9]])
            result = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v",
                coord_col="x", max_mape_pct=10.0,
            )
            self.assertEqual(len(result["out_of_bounds_points"]), 2)
            self.assertEqual(result["status"], "WARN")
            self.assertEqual(result["coverage"]["coverage_pct"], 100.0)
            self.assertTrue(result["coverage"]["meets_requirement"])

            nonfinite = root / "nan.csv"
            _write_csv(nonfinite, ["x", "v"], [[0.0, 8.8], [0.5, "nan"], [1.0, 8.9]])
            with self.assertRaises(ValueError):
                validate_field_vs_cfd(
                    measured_csv=measured, cfd_csv=nonfinite, measured_col="v",
                    cfd_col="v", coord_col="x",
                )

    def test_committed_receipt_keeps_coverage_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run"
            init_run(run_dir, mode="post-only", decision="phase1a coverage projection")
            measured = root / "m.csv"
            cfd = root / "c.csv"
            _write_csv(measured, ["id", "v"], [[1, 10.0], [2, 20.0], [3, 30.0], [4, 40.0]])
            _write_csv(cfd, ["id", "v"], [[1, 10.0], [2, 20.0]])
            receipt = validate_field_vs_cfd(
                measured_csv=measured, cfd_csv=cfd, measured_col="v", cfd_col="v",
                id_col="id", run_dir=run_dir,
            )
            json.dumps(receipt, allow_nan=False)
            self.assertEqual(receipt["status"], "WARN")
            self.assertEqual(receipt["evidence_status"], "WARN")
            self.assertEqual(receipt["coverage"]["coverage_pct"], 50.0)
            self.assertEqual(receipt["provenance"]["coverage"]["matched_points"], 2)
            stored = RunArtifactStore(run_dir).read_json("derived/l4a_field_validation.json")
            self.assertEqual(stored.status, stored.OK)
            self.assertEqual(stored.data["coverage"], receipt["coverage"])
            self.assertEqual(stored.data["evidence_status"], "WARN")


if __name__ == "__main__":
    unittest.main()
