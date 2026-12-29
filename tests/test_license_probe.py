"""A launch alone, backend availability and profile hashes cannot certify a checkout."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

from omp_fluent_mcp.cli import main
from omp_platform.jobs.supervision import reserved_workstation_resources
from tests.test_execution_closure import LocalEndpoint
from tests.workstation import isolated_workstation
from pyfluent_mcp_compat.license_probe import _checkout, _release, check_license


class Checkout(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(tempfile, "tempdir", str(self.root)))
        self.enterContext(isolated_workstation(self.root))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_MAX_SLOTS="1"))
        self.enterContext(patch("psutil.virtual_memory", return_value=Mock(available=40 * 10**9)))

    def launcher(self):
        session = LocalEndpoint()
        self.addCleanup(session.close)
        session.exit_error = False
        session.finished = True
        session.health_check = Mock(is_serving=True)
        session.get_fluent_version = Mock()
        session.get_fluent_version.return_value.value = "24.2.0"
        session.exit = Mock(wraps=session.exit)
        return Mock(side_effect=session.launch, return_value=session)

    def test_probe_reports_only_observed_numeric_build_even_if_shutdown_fails(self):
        for finished in (True, False):
            with self.subTest(finished=finished):
                launch = self.launcher()
                session = launch.return_value
                session.application_runtime = Mock()
                session.application_runtime.get_build_info.return_value.build_id = 12345
                session.finished = finished
                result = _checkout(launch)
                self.assertEqual(result['status'], 'PROBE_PASS' if finished else 'UNKNOWN')
                self.assertEqual(result['build_id'], '12345')
                self.assertEqual(result['product_version'], '24.2.0')

    def test_no_build_fallback_or_licensing_gate_from_optional_sdk_read(self):
        for unexpected in ('sensitive-host-output', None):
            with self.subTest(unexpected=unexpected):
                launch = self.launcher()
                api = launch.return_value.application_runtime = Mock()
                if unexpected is None:
                    api.get_build_info.side_effect = RuntimeError('sensitive-error')
                else:
                    api.get_build_info.return_value.build_id = unexpected
                result = _checkout(launch)
                self.assertEqual(result['status'], 'PROBE_PASS')
                self.assertIsNone(result['build_id'])
                self.assertNotIn('sensitive', json.dumps(result))

    def test_exit_acknowledgement_without_process_death_cannot_pass(self):
        launch = self.launcher()
        launch.return_value.finished = False
        result = _checkout(launch)
        self.assertIsNone(launch.return_value.proc.poll())
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["stage"], "exit")
        self.assertEqual(result["process_state"], "alive")
        self.assertIsNone(result.get("exit_proof"))

    def test_sdk_finishes_before_the_last_observed_process_exits(self):
        from omp_platform.store._external import exit_observation

        launch = self.launcher()
        session = launch.return_value
        session.finished = False
        session.wait_process_finished = lambda wait: True
        observations = []

        def finish_after_observation(fact):
            result = exit_observation(fact)
            observations.append(result[0])
            if result[0] == 'alive':
                session.close()  # Real child exits after the first kernel observation.
            return result

        with patch('pyfluent_mcp_compat.backends.lifecycle.exit_observation', finish_after_observation):
            result = _checkout(launch)
        self.assertEqual(session.proc.returncode, 0)
        self.assertEqual(result['status'], 'PROBE_PASS', result)
        self.assertEqual(observations, ['alive', 'exited'])
        self.assertEqual(result['process_state'], 'exited')
        self.assertEqual(launch.call_count, 1)
        session.exit.assert_called_once_with()

    def test_sdk_success_cannot_release_a_surviving_tree_at_the_deadline(self):
        from pyfluent_mcp_compat.backends.lifecycle import SessionLifetime

        launch = self.launcher()
        session = launch.return_value
        session.finished = False
        session.wait_process_finished = lambda wait: True
        life = SessionLifetime()
        result = life.close(life.launch(launch), wait=0.01)
        self.assertIsNone(session.proc.poll())
        self.assertTrue(result['wait_confirmed'])
        self.assertEqual(result['process_state'], 'alive')
        self.assertFalse(result['exited'])
        self.assertIsNone(result['exit_proof'])

    def test_unconfirmed_probe_releases_only_after_reported_tree_leaves(self):
        launch = self.launcher()
        launch.return_value.finished = False
        job = Mock(status='completed', result=_checkout(launch), elapsed_s=0.1)
        with patch('omp_platform.jobs.batch_runner.BatchSubprocessRunner.run_batch', return_value=job) as run:
            result = check_license()
            self.assertEqual(result['status'], 'UNKNOWN')
            self.assertNotIn('observation', result)
            self.assertNotIn('exit_proof', result)
            self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
            self.assertEqual(check_license()['stage'], 'workstation_busy')
            run.assert_called_once()
        launch.return_value.close()
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        self.assertEqual(launch.call_count, 1)


    def test_worker_success_without_exit_proof_retains_the_slot(self):
        job = Mock(status="completed", result=dict(status="PROBE_PASS"), elapsed_s=0.1)
        with patch("omp_platform.jobs.batch_runner.BatchSubprocessRunner.run_batch", return_value=job) as run:
            result = check_license()
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(reserved_workstation_resources()["reserved_cores"], 1)
            self.assertEqual(check_license()["stage"], "workstation_busy")
            run.assert_called_once()

    def test_independent_child_checkout_releases_only_with_local_exit_proof(self):
        from pyfluent_mcp_compat import license_probe

        # Use the real bounded runner and probe entry point without importing the installed SDK.
        script = Path(license_probe.__file__).resolve()
        stub = self.root / "checkout.py"
        stub.write_text(f"""
import atexit, os, runpy, subprocess, sys, tempfile
from types import ModuleType, SimpleNamespace

tempfile.tempdir = os.getcwd()

def launch(**kwargs):
    python = getattr(sys, '_base_executable', None) or sys.executable
    proc = subprocess.Popen([python, '-I', '-S', '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE)
    def close():
        proc.stdin.close()
        proc.wait(timeout=15)
    atexit.register(close)
    return SimpleNamespace(connection_properties=SimpleNamespace(fluent_host_pid=proc.pid, cortex_pid=proc.pid),
                           health_check=SimpleNamespace(is_serving=True), exit=close,
                           get_fluent_version=lambda: SimpleNamespace(value='24.2.0'))

sys.modules['ansys'] = ModuleType('ansys')
sys.modules['ansys.fluent'] = ModuleType('ansys.fluent')
sys.modules['ansys.fluent.core'] = ModuleType('ansys.fluent.core')
sys.modules['ansys.fluent.core'].launch_fluent = launch
assert os.environ.get('PYTHONPATH') == {str(script.parents[1])!r}, 'missing isolated package root'
runpy.run_path({str(script)!r}, run_name='__main__')
""", encoding="utf8")
        with patch.object(license_probe, "__file__", str(stub)):
            result = check_license()
        self.assertEqual(result["status"], "PROBE_PASS", result)
        self.assertEqual(result["process_state"], "exited")
        self.assertNotIn("exit_proof", result)
        self.assertEqual(reserved_workstation_resources()["reserved_cores"], 0)

    def test_invalid_worker_proof_does_not_clear_workstation(self):
        job = Mock(status="completed", result=dict(status="PROBE_PASS", exit_proof="exited"), elapsed_s=0.1)
        with patch("omp_platform.jobs.batch_runner.BatchSubprocessRunner.run_batch", return_value=job):
            self.assertEqual(check_license()["status"], "UNKNOWN")
        self.assertEqual(reserved_workstation_resources()["reserved_cores"], 1)

    def test_missing_sdk_does_not_consume_the_slot(self):
        job = Mock(status="completed", result=dict(status="UNKNOWN", stage="pyfluent_unavailable"), elapsed_s=0.1)
        with patch("omp_platform.jobs.batch_runner.BatchSubprocessRunner.run_batch", return_value=job) as run:
            for _ in range(2):
                self.assertEqual(check_license()["stage"], "pyfluent_unavailable")
                self.assertEqual(reserved_workstation_resources()["reserved_cores"], 0)
            self.assertEqual(run.call_count, 2)

    def test_windows_handle_delay_retries_only_cleanup(self):
        directory = Mock()
        directory.cleanup.side_effect = [PermissionError(), None]
        with patch("pyfluent_mcp_compat.license_probe.time.sleep"):
            self.assertEqual(_release(directory), "released")
            self.assertEqual(directory.cleanup.call_count, 2)
            directory.cleanup.side_effect = PermissionError()
            self.assertEqual(_release(directory), "pending")

    def test_healthy_launched_session_must_exit(self):
        launch = self.launcher()
        self.assertEqual(_checkout(launch)["status"], "PROBE_PASS")
        self.assertEqual(launch.call_args.kwargs["processor_count"], 1)
        self.assertFalse(launch.call_args.kwargs["start_transcript"])
        launch.return_value.exit.assert_called_once_with()
        for failure in ("health", "version", "exit"):
            launch = self.launcher()
            session = launch.return_value
            if failure == "health":
                session.health_check.is_serving = None
            elif failure == "version":
                session.get_fluent_version.side_effect = RuntimeError("sensitive")
            else:
                session.exit.side_effect = RuntimeError("sensitive")
            result = _checkout(launch)
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(result["stage"], failure)
            self.assertNotIn("sensitive", json.dumps(result))
            session.exit.assert_called_once_with()

    def test_no_command_secrets_or_false_pass_from_failed_worker(self):
        launch = Mock(side_effect=OSError(95, "sensitive"))
        failure = _checkout(launch)
        self.assertEqual(failure["error_code"], 95)
        self.assertNotIn("sensitive", json.dumps(failure))
        job = Mock(status="timeout", result=dict(status="PROBE_PASS"), returncode=None, stderr_tail="sensitive")
        with patch("omp_platform.jobs.batch_runner.BatchSubprocessRunner.run_batch", return_value=job) as run:
            result = check_license(license_file="sensitive")
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(result["stage"], "timeout")
            self.assertEqual(reserved_workstation_resources()["reserved_cores"], 1)
            self.assertNotIn("sensitive", json.dumps(result))
            self.assertEqual(run.call_args.kwargs["payload"], {})
            run.assert_called_once()

    def test_doctor_only_probes_on_explicit_request(self):
        output = StringIO()
        with (patch("pyfluent_mcp_compat.license_probe.check_license") as probe,
              patch("omp_fluent_mcp.cli.run_doctor", return_value=dict(overall="OK")),
              redirect_stdout(output)):
            self.assertEqual(main(["doctor"]), 0)
            probe.assert_not_called()
            probe.return_value = dict(status="UNKNOWN")
            self.assertEqual(main(["doctor", "--check-license"]), 1)
            probe.assert_called_once()
            probe.return_value = dict(status="PROBE_PASS")
            self.assertEqual(main(["doctor", "--check-license"]), 0)
