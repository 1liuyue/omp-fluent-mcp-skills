"""One opt-in, bounded local solver checkout. No case reads or setup changes."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time


def _checkout(launch):
    stage = "launch"
    try:
        session = launch(product_version="24.2", dimension=3, precision="double", processor_count=1,
                         mode="solver", ui_mode="no_gui", cwd=os.getcwd(), start_timeout=90,
                         start_transcript=False)
        try:
            stage = "health"
            serving = session.health_check.is_serving
            stage = "version"
            version = session.get_fluent_version().value
        finally:
            failure_stage = stage
            stage = "exit"
            session.exit()
            stage = failure_stage
    except Exception as exc:
        # The launch command, server-info credentials and license endpoint can be in the exception.
        code = getattr(exc, "errno", None)
        return dict(status="UNKNOWN", stage=stage, error_type=type(exc).__name__,
                    error_code=code if type(code) is int else None)
    if serving is not True or version != "24.2.0":
        return dict(status="UNKNOWN", stage="health" if serving is not True else "version")
    return dict(status="PROBE_PASS", stage="completed", product_version=version, cores=1)


def _release(directory):
    # Windows can hold the solver's transcript handle briefly after session.exit().
    for delay in (0, .1, .25, .5, 1., 2., 3.):
        if delay:
            time.sleep(delay)
        try:
            directory.cleanup()
        except PermissionError:
            continue
        except OSError:
            return "pending"
        return "released"
    return "pending"


def check_license(*, ansys_root=None, license_file=None):
    from omp_platform.jobs.batch_runner import BatchSubprocessRunner
    from omp_platform.jobs.supervision import workstation_slot
    from omp_platform.store import RunStoreError

    env = {"OPENBLAS_NUM_THREADS": "1"}
    if ansys_root:
        env["AWP_ROOT242"] = ansys_root
    endpoint = license_file or os.environ.get("ANSYSLMD_LICENSE_FILE")
    if endpoint:
        env["ANSYSLMD_LICENSE_FILE"] = endpoint
    runner = BatchSubprocessRunner(allowed_executables=[sys.executable])
    try:
        with workstation_slot(max_slots=1, reserve_cores=1):
            directory = tempfile.TemporaryDirectory(prefix="omp-probe-")
            try:
                job = runner.run_batch(executable=sys.executable, script_path=__file__, work_dir=directory.name,
                                       payload={}, extra_env=env, timeout_s=135)
            finally:
                cleanup = _release(directory)
    except RunStoreError:
        return dict(status="UNKNOWN", stage="workstation_busy")
    except (OSError, UnicodeError) as exc:
        return dict(status="UNKNOWN", stage="worker", error_type=type(exc).__name__)
    if job.status != "completed" or not job.result:
        return dict(status="UNKNOWN", stage="timeout" if job.status == "timeout" else "worker",
                    returncode=job.returncode, cleanup=cleanup)
    return dict(job.result, elapsed_s=job.elapsed_s, cleanup=cleanup)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        from ansys.fluent.core import launch_fluent
    except ImportError:
        result = dict(status="UNKNOWN", stage="pyfluent_unavailable")
    else:
        result = _checkout(launch_fluent)
    args.out.write_text(json.dumps(result, allow_nan=False), encoding="utf8")
