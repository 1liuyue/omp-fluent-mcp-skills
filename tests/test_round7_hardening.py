"""Round-7 hardening regression tests for report fail-closed sync, oob_auth TTL NaN defense, and atomic_write_text safety."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from omp_platform.post.report import _render_sections, build_offline_report, check_report_sync
from omp_platform.security import OobAuthError, PathSecurityError, atomic_write_text, compute_approval_hmac, verify_oob_approval
from omp_platform.store import RunStore
from omp_platform.verdicts import Verdict


class TestRound7Hardening(unittest.TestCase):
    def test_report_empty_gates_is_unknown_and_missing_recovery_marker_is_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-r7"
            store = RunStore(run_dir)
            store.init_run(run_id="run-r7", decision="round-7 test")

            # Empty gates must NEVER yield EVIDENCE-COMPLETE (all([]) == True trap)
            with store._connect() as conn:
                conn.execute("DELETE FROM gates")
            overall, _, _ = _render_sections(store)
            self.assertEqual(overall, Verdict.UNKNOWN)

            # Build report normally, then strip the recovery auto-sync block
            build_offline_report(run_dir)
            ok_sync = check_report_sync(run_dir)
            self.assertEqual(ok_sync["status"], "ok")

            rpath = run_dir / "result" / "report.md"
            text = rpath.read_text(encoding="utf-8")
            start = text.index("<!-- omp:auto:recovery:start -->")
            end = text.index("<!-- omp:auto:recovery:end -->") + len("<!-- omp:auto:recovery:end -->")
            tampered = text[:start] + text[end:]
            rpath.write_text(tampered, encoding="utf-8")

            stale_sync = check_report_sync(run_dir)
            self.assertEqual(stale_sync["status"], "stale")
            self.assertIn(
                {"section": "recovery", "reason": "missing_auto_sync_marker"},
                stale_sync["sync_errors"],
            )

    def test_oob_auth_rejects_nan_bool_and_non_positive_ttl_window(self) -> None:
        secret = "unit-test-secret"
        with mock.patch.dict(os.environ, {"OMP_FLUENT_APPROVAL_SECRET": secret}):
            with self.assertRaises(OobAuthError) as ctx_nan:
                verify_oob_approval(
                    action="grant_approve",
                    target_id="g1",
                    actor="alice",
                    approval_token="deadbeef",
                    issued_at=float("nan"),  # type: ignore[arg-type]
                )
            self.assertEqual(ctx_nan.exception.code, "invalid_approval_timestamp")

            with self.assertRaises(OobAuthError) as ctx_bool:
                verify_oob_approval(
                    action="grant_approve",
                    target_id="g1",
                    actor="alice",
                    approval_token="deadbeef",
                    issued_at=True,  # type: ignore[arg-type]
                )
            self.assertEqual(ctx_bool.exception.code, "invalid_approval_timestamp")

            with self.assertRaises(OobAuthError) as ctx_win:
                verify_oob_approval(
                    action="grant_approve",
                    target_id="g1",
                    actor="alice",
                    approval_token="deadbeef",
                    issued_at=int(time.time()),
                    max_age_seconds=0,
                )
            self.assertEqual(ctx_win.exception.code, "invalid_approval_window")

            now = int(time.time())
            tok = compute_approval_hmac(
                secret,
                action="grant_approve",
                target_id="g1",
                actor="alice",
                run_id="r7",
                nonce="n1",
                issued_at=now,
            )
            res = verify_oob_approval(
                action="grant_approve",
                target_id="g1",
                actor="alice",
                run_id="r7",
                nonce="n1",
                issued_at=now,
                approval_token=tok,
            )
            self.assertEqual(res["approval_method"], "oob-hmac-token")

    def test_atomic_write_text_refuses_symlink_or_reparse_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.txt"
            with mock.patch("omp_platform.security.paths._is_reparse_or_symlink", return_value=True):
                with self.assertRaises(PathSecurityError):
                    atomic_write_text(target, "should-not-write")
            self.assertFalse(target.exists())

            written = atomic_write_text(target, "ok\n")
            self.assertEqual(written.read_text(encoding="utf-8"), "ok\n")
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_atomic_write_text_retries_transient_windows_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "manifest.json"
            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(src: Path, dst: Path) -> None:
                calls["n"] += 1
                if calls["n"] < 3:
                    raise PermissionError(5, "Access is denied", str(src))
                real_replace(src, dst)

            with mock.patch("omp_platform.security.paths.os.replace", side_effect=flaky_replace):
                atomic_write_text(target, '{"ok": true}\n')
            self.assertEqual(calls["n"], 3)
            self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": true}\n')
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
