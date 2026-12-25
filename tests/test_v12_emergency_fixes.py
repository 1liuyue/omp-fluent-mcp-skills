"""Regression tests for v12 emergency fixes (ProgressLease propagation, monitored vector recovery, float RGB audit)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from omp_platform.jobs.supervision import ProgressLease, SolveGuard
from omp_platform.store import RunStore
from omp_platform.tx.saga import SagaExecutor
from omp_platform.viz.audit import check_image_content
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer


class V12EmergencyFixesTests(unittest.TestCase):
    def test_progress_lease_propagates_through_server_saga_and_solve_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-lease"
            store = RunStore(run_dir)
            store.init_run(decision="lease propagation", run_id="lease-1")
            prop = store.propose_grant(scope="write-approved", allow_actions=["solve"])
            grant = store.approve_grant_oob(nonce=prop["challenge_nonce"], grantor="eng")
            store.set_kv("solve_job", {"job_id": "j1", "state": "running", "worker": "w-1", "lease_until": time.time() + 60})

            lease = ProgressLease()
            srv = OmpMcpServer(backend_mode="fake", allowed_roots=[Path(tmp)])
            srv.progress_lease = lease
            executor = SagaExecutor(store, FakeFluentBackend(), progress_lease=srv.progress_lease)
            self.assertIs(executor.progress_lease, lease)

            t0 = lease.last_progress_monotonic
            time.sleep(0.02)
            guard = SolveGuard(
                store,
                "w-1",
                grant,
                {"max_wall_seconds": 60, "min_free_disk_gb": 0},
                "tx-1",
                progress_lease=executor.progress_lease,
            )
            guard()
            self.assertGreater(lease.last_progress_monotonic, t0)

    def test_check_image_content_handles_float_0_1_rgb_and_still_catches_all_black(self) -> None:
        # Valid float [0.0, 1.0] gradient contour image must pass instead of false-failing as all-black
        x = np.linspace(0.0, 1.0, 64, dtype=np.float32)
        grad = np.stack([np.tile(x, (64, 1)), np.tile(x[::-1], (64, 1)), np.full((64, 64), 0.5, dtype=np.float32)], axis=-1)
        ok = check_image_content(grad)
        self.assertEqual(ok["verdict"], "EVIDENCE-COMPLETE", ok)
        self.assertTrue(ok["pixel_scale_normalized"])

        # All-zero float [0.0, 1.0] image must still be caught as all_black_image
        zeros = np.zeros((32, 32, 3), dtype=np.float32)
        bad = check_image_content(zeros)
        self.assertEqual(bad["verdict"], "FAIL")
        self.assertEqual(bad["reason"], "all_black_image")

        # Integer uint8 [0, 1] dark image must NOT be rescaled into [0, 255]
        dark_u8 = np.zeros((32, 32, 3), dtype=np.uint8)
        dark_u8[:16, :16, :] = 1
        bad_u8 = check_image_content(dark_u8)
        self.assertEqual(bad_u8["verdict"], "FAIL")
        self.assertFalse(bad_u8["pixel_scale_normalized"])


if __name__ == "__main__":
    unittest.main()
