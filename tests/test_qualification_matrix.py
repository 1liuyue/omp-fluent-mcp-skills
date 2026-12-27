"""Scope claims to reviewed operations and their exact host evidence."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.eval.qualification import _matrix, qualification_report


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.result = dict(dimension=3, mode="solver", live_solve=True, readback_verified=True,
                           receipt_sha256="1"*64, operations=["turbulence_sst_k_omega"])

    def test_no_inheritance_from_live_operations(self):
        rows = {r["capability_id"]: r for r in _matrix([self.result], 3)}
        sst = rows["turbulence.sst_k_omega"]
        self.assertEqual(sst["live"], "native_readback")
        self.assertEqual(sst["tested"], "cold_replay")
        self.assertEqual(sst["independent_experiment"], "UNKNOWN")
        self.assertEqual(rows["turbulence.laminar"]["live"], "UNKNOWN")
        self.assertFalse(rows["boundary.axis"]["implemented"])
        self.assertEqual(rows["time.transient"]["receipts"], [])

    def test_reject_duplicate_wrong_dimension_and_unverified_operations(self):
        for results in ([self.result]*2, [dict(self.result, dimension=2)],
                        [dict(self.result, readback_verified=False)],
                        [dict(self.result, operations=["other"])]):
            with self.assertRaises(ValueError):
                _matrix(results, 3)

    def test_read_only_replay_binds_profile_and_run(self):
        with tempfile.TemporaryDirectory() as tmp, patch(
                "pyfluent_mcp_compat.operation_qualification.qualify_operations") as verify:
            run = Path(tmp).resolve()
            profile = run / "profile"
            profile.write_bytes(b"initial")
            verify.return_value = dict(published=False, results=[self.result], scope="operation_readback")
            out = qualification_report(profile, [run], dimension=3)
            self.assertFalse(out["published"])
            verify.assert_called_once_with(profile, [run], publish=False, delegated=False)

            def change(*args, **kwargs):
                profile.write_bytes(b"changed")
                return verify.return_value

            verify.side_effect = change
            with self.assertRaisesRegex(ValueError, "changed_profile"):
                qualification_report(profile, [run], dimension=3)
