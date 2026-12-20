"""P1 tests for BatchSubprocessRunner (IPC, allowlist, non-zero no-retry, timeout kill)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from omp_platform.jobs import BatchSubprocessRunner, JobExecutionError


class TestBatchSubprocessRunner(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.work_dir = Path(self._tmp.name) / "jobs"
        self.work_dir.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_happy_path_json_ipc(self) -> None:
        script = self.work_dir / "worker_ok.py"
        script.write_text(
            "import argparse, json\n"
            "p = argparse.ArgumentParser()\n"
            "p.add_argument('--job', required=True)\n"
            "p.add_argument('--out', required=True)\n"
            "args = p.parse_args()\n"
            "job = json.loads(open(args.job, encoding='utf-8').read())\n"
            "out = {'doubled': job['value'] * 2}\n"
            "open(args.out, 'w', encoding='utf-8').write(json.dumps(out))\n",
            encoding="utf-8",
        )
        runner = BatchSubprocessRunner(allowed_executables=[sys.executable])
        rec = runner.run_batch(
            executable=sys.executable,
            script_path=script,
            payload={"value": 21},
            work_dir=self.work_dir,
            timeout_s=15.0,
        )
        self.assertEqual(rec.status, "completed")
        self.assertEqual(rec.returncode, 0)
        self.assertEqual(rec.result, {"doubled": 42})
        self.assertTrue(Path(rec.job_file).is_file())
        self.assertTrue(Path(rec.result_file).is_file())

    def test_rejects_disallowed_executable(self) -> None:
        script = self.work_dir / "noop.py"
        script.write_text("pass\n", encoding="utf-8")
        runner = BatchSubprocessRunner(allowed_executables=[self.work_dir / "other_python.exe"])
        with self.assertRaises(JobExecutionError) as ctx:
            runner.run_batch(
                executable=sys.executable,
                script_path=script,
                payload={},
                work_dir=self.work_dir,
            )
        self.assertEqual(ctx.exception.code, "executable_not_allowed")

    def test_nonzero_exit_does_not_retry(self) -> None:
        counter_file = self.work_dir / "runs.txt"
        script = self.work_dir / "worker_fail.py"
        script.write_text(
            "import sys\n"
            f"open({str(counter_file)!r}, 'a', encoding='utf-8').write('1\\n')\n"
            "sys.stderr.write('boom')\n"
            "sys.exit(7)\n",
            encoding="utf-8",
        )
        runner = BatchSubprocessRunner(allowed_executables=[sys.executable])
        rec = runner.run_batch(
            executable=sys.executable,
            script_path=script,
            payload={},
            work_dir=self.work_dir,
            timeout_s=15.0,
        )
        self.assertEqual(rec.status, "failed")
        self.assertEqual(rec.returncode, 7)
        self.assertIn("boom", rec.stderr_tail)
        self.assertEqual(len(counter_file.read_text(encoding="utf-8").splitlines()), 1)

    def test_timeout_kills_process_cleanly(self) -> None:
        script = self.work_dir / "worker_sleep.py"
        script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        runner = BatchSubprocessRunner(allowed_executables=[sys.executable])
        rec = runner.run_batch(
            executable=sys.executable,
            script_path=script,
            payload={},
            work_dir=self.work_dir,
            timeout_s=0.5,
        )
        self.assertEqual(rec.status, "timeout")
        self.assertIsNone(rec.result)

    def test_corrupt_result_json_returns_failed_record(self) -> None:
        script = self.work_dir / "worker_bad_json.py"
        script.write_text(
            "import argparse\n"
            "p = argparse.ArgumentParser()\n"
            "p.add_argument('--job', required=True)\n"
            "p.add_argument('--out', required=True)\n"
            "args = p.parse_args()\n"
            "open(args.out, 'w', encoding='utf-8').write('{truncated')\n",
            encoding="utf-8",
        )
        runner = BatchSubprocessRunner(allowed_executables=[sys.executable])
        rec = runner.run_batch(
            executable=sys.executable,
            script_path=script,
            payload={},
            work_dir=self.work_dir,
            timeout_s=15.0,
        )
        self.assertEqual(rec.status, "failed")
        self.assertIn("invalid_result_json", rec.stderr_tail)

    def test_missing_script_rejected_before_spawn(self) -> None:
        runner = BatchSubprocessRunner(allowed_executables=[sys.executable])
        with self.assertRaises(JobExecutionError) as ctx:
            runner.run_batch(
                executable=sys.executable,
                script_path=self.work_dir / "does_not_exist.py",
                payload={},
                work_dir=self.work_dir,
            )
        self.assertEqual(ctx.exception.code, "script_not_found")


if __name__ == "__main__":
    unittest.main()
