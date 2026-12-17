"""LA-2: every real L4a producer commits one unified, versioned receipt."""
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
from omp_platform.gci_sensitivity import compute_gci, rank_sensitivity  # noqa: E402
from omp_platform.l4a_artifacts import (  # noqa: E402
    L4A_PRODUCER_ARTIFACTS,
    L4A_RECEIPT_SCHEMA_VERSION,
    RESERVED_L4A_ARTIFACTS,
    read_l4a_receipt,
)
from omp_platform.l4a_artifacts import build_l4a_gate_plan  # noqa: E402
from omp_platform.yplus_audit import audit_yplus_arrays  # noqa: E402

ENVELOPE_KEYS = {
    "schema_version",
    "kind",
    "producer",
    "status",
    "evidence_status",
    "confidence",
    "warnings",
    "metrics",
    "thresholds",
    "sensitivity",
    "rollback",
    "provenance",
    "result_version",
    "locator",
}


def _csv(path: Path, xs: list[float], ys: list[float]) -> None:
    path.write_text(
        "x,v\n" + "".join(f"{x},{y}\n" for x, y in zip(xs, ys)),
        encoding="utf-8",
    )


class UnifiedL4aProducerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "run"
        init_run(self.run_dir, mode="post-only", decision="LA-2 unified producers")
        self.measured = self.base / "measured.csv"
        self.cfd = self.base / "cfd.csv"
        _csv(self.measured, [0, 1, 2], [10.0, 10.1, 10.2])
        _csv(self.cfd, [0, 1, 2], [10.0, 10.1, 10.2])

    def _field(self, *, run_dir=None):
        return validate_field_vs_cfd(
            measured_csv=self.measured,
            cfd_csv=self.cfd,
            measured_col="v",
            coord_col="x",
            max_loa_pct=5.0,
            run_dir=run_dir,
        )

    def _gci(self, *, run_dir=None):
        return compute_gci(
            n_fine=18000,
            n_medium=8000,
            n_coarse=4500,
            phi_fine=6.063,
            phi_medium=5.972,
            phi_coarse=5.863,
            dim=2,
            run_dir=run_dir,
        )

    def _sensitivity(self, *, run_dir=None, parameter="roughness", value=120.0):
        return rank_sensitivity(
            baseline_value=100.0,
            perturbations=[{"parameter": parameter, "tier": "C", "perturbed_value": value}],
            run_dir=run_dir,
        )

    def _yplus(self, *, run_dir=None):
        return audit_yplus_arrays(
            [40.0, 60.0, 120.0],
            face_areas=[1.0, 1.0, 1.0],
            wall_treatment="standard-wall-fn",
            run_dir=run_dir,
        )

    def _commit_all(self) -> dict[str, dict]:
        return {
            "l4a_field_validation.json": self._field(run_dir=self.run_dir),
            "l4a_yplus_audit.json": self._yplus(run_dir=self.run_dir),
            "l4a_gci.json": self._gci(run_dir=self.run_dir),
            "l4a_sensitivity.json": self._sensitivity(run_dir=self.run_dir),
        }

    def test_all_real_producers_commit_unified_schema(self) -> None:
        receipts = self._commit_all()
        store = RunArtifactStore(self.run_dir)
        for filename, receipt in receipts.items():
            with self.subTest(filename=filename):
                self.assertTrue(ENVELOPE_KEYS.issubset(receipt))
                self.assertEqual(receipt["schema_version"], L4A_RECEIPT_SCHEMA_VERSION)
                self.assertEqual(receipt["evidence_status"], receipt["status"])
                self.assertEqual(receipt["locator"], f"derived/{filename}")
                self.assertEqual(receipt["result_version"], "v1")
                persisted = json.loads(
                    store.path_for(f"derived/{filename}").read_text(encoding="utf-8")
                )
                self.assertEqual(persisted, receipt)
                self.assertEqual(read_l4a_receipt(self.run_dir, filename), receipt)

    def test_metric_formulas_and_thresholds_are_unchanged(self) -> None:
        receipts = self._commit_all()
        gci = receipts["l4a_gci.json"]
        self.assertAlmostEqual(gci["apparent_order_p"], 1.534, places=2)
        self.assertAlmostEqual(gci["gci_fine_21_pct"], 2.175, places=1)
        self.assertEqual(gci["thresholds"], {"max_gci_fine_pct": 2.0})
        self.assertEqual(gci["metrics"]["gci_fine_21_pct"], gci["gci_fine_21_pct"])

        field = receipts["l4a_field_validation.json"]
        self.assertEqual(field["status"], "EVIDENCE-COMPLETE")
        self.assertEqual(
            field["thresholds"],
            {"max_mape_pct": 10.0, "warn_mape_pct": 20.0, "max_loa_pct": 5.0},
        )
        self.assertEqual(field["metrics"]["mae"], 0.0)
        self.assertEqual(field["metrics"]["r_squared"], 1.0)

        sensitivity = receipts["l4a_sensitivity.json"]
        self.assertEqual(sensitivity["dominant_class_c_parameters"], ["roughness"])
        self.assertEqual(sensitivity["thresholds"], {"flip_threshold_pct": 5.0})
        self.assertEqual(sensitivity["rollback"], {"required": True, "target": "L0"})

    def test_in_memory_envelopes_do_not_persist(self) -> None:
        receipts = (self._field(), self._gci(), self._sensitivity(), self._yplus())
        for receipt in receipts:
            self.assertTrue(ENVELOPE_KEYS.issubset(receipt))
            self.assertIsNone(receipt["locator"])
            self.assertIsNone(receipt["result_version"])
        store = RunArtifactStore(self.run_dir)
        for filename in L4A_PRODUCER_ARTIFACTS:
            self.assertFalse(store.path_for(f"derived/{filename}").exists())

    def test_sensitivity_backfill_is_versioned_without_rewriting_run(self) -> None:
        run_path = RunArtifactStore(self.run_dir).path_for("run.json")
        run = json.loads(run_path.read_text(encoding="utf-8"))
        run["input_provenance"] = [
            {"parameter": "roughness", "tier": "C", "source": "assumed", "sensitivity_evidence": None},
            {"parameter": "other", "tier": "C", "source": "assumed", "sensitivity_evidence": None},
        ]
        run_path.write_text(json.dumps(run, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        before = run_path.read_bytes()

        first = self._sensitivity(run_dir=self.run_dir, parameter="roughness")
        self.assertEqual(first["result_version"], "v1")
        first_link = first["provenance"]["sensitivity_evidence"]
        self.assertEqual(first_link["locator"], "derived/l4a_sensitivity.json")
        self.assertEqual(first_link["backfilled_parameters"], ["roughness"])
        self.assertEqual(run_path.read_bytes(), before)

        second = self._sensitivity(run_dir=self.run_dir, parameter="other")
        self.assertEqual(second["result_version"], "v2")
        second_link = second["provenance"]["sensitivity_evidence"]
        self.assertEqual(second_link["backfilled_parameters"], ["other"])
        self.assertEqual(run_path.read_bytes(), before)

        store = RunArtifactStore(self.run_dir)
        self.assertEqual(read_l4a_receipt(self.run_dir, "l4a_sensitivity.json"), second)
        v1 = json.loads(store.path_for("derived/l4a_sensitivity.json", version="v1").read_text(encoding="utf-8"))
        self.assertEqual(v1["provenance"]["sensitivity_evidence"]["backfilled_parameters"], ["roughness"])
        current = json.loads(store.path_for("current.json").read_text(encoding="utf-8"))
        self.assertEqual(current["result_version"], "v2")
        self.assertEqual(current["signoff_status"], "pending-signoff")

        manifest = json.loads(store.path_for("manifest.json").read_text(encoding="utf-8"))
        keys = [
            key for key, item in manifest["artifacts"].items()
            if str(item.get("path", "")).endswith("l4a_sensitivity.json")
        ]
        self.assertEqual(keys, ["l4a_sensitivity"])

    def test_reserved_artifacts_are_excluded_from_expected_producers(self) -> None:
        self._commit_all()
        store = RunArtifactStore(self.run_dir)
        derived_dir = store.path_for("derived/l4a_gci.json").parent
        produced = {path.name for path in derived_dir.glob("l4a_*.json")}
        self.assertEqual(produced, set(L4A_PRODUCER_ARTIFACTS))
        self.assertTrue(set(RESERVED_L4A_ARTIFACTS).isdisjoint(produced))
        for name in RESERVED_L4A_ARTIFACTS:
            self.assertFalse(store.path_for(f"derived/{name}").exists())

        plan = build_l4a_gate_plan(self.run_dir)
        for gate in ("time_step_independence", "statistical_stationarity", "cross_run_comparability"):
            self.assertNotIn(gate, plan)


if __name__ == "__main__":
    unittest.main()
