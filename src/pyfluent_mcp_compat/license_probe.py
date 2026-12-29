"""One opt-in, bounded local solver checkout. No case reads or setup changes."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

_PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])


def _observed_build(session):
    """Build is diagnostic, not a substitute for a checkout or an execution identity."""
    try:
        build = session.application_runtime.get_build_info().build_id
    except (AttributeError, RuntimeError, OSError, ValueError, TypeError):
        return None
    if type(build) in (int, str) and re.fullmatch(r"[1-9][0-9]*", str(build)):
        return str(build)
    return None


def _checkout(launch):
    from pyfluent_mcp_compat.backends.lifecycle import SessionLifetime

    life = SessionLifetime()
    stage = "launch"
    closure = {}
    identity = {}
    try:
        session = life.launch(launch, product_version="24.2", dimension=3, precision="double", processor_count=1,
                              mode="solver", ui_mode="no_gui", cwd=os.getcwd(), start_timeout=90,
                              start_transcript=False)
        try:
            stage = "health"
            serving = session.health_check.is_serving
            stage = "version"
            version = session.get_fluent_version().value
            if isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
                identity["product_version"] = version
            identity["build_id"] = _observed_build(session)
        finally:
            failure_stage = stage
            stage = "exit"
            closure = life.close(session, wait=15)
            if not closure['exited']:
                closure['observation'] = {k: life.exposure.fact.get(k) for k in ('host', 'boot', 'processes', 'incomplete')}
            stage = failure_stage
    except Exception as exc:
        # The launch command, server-info credentials and license endpoint can be in the exception.
        code = getattr(exc, "errno", None)
        return dict(status="UNKNOWN", stage=stage, error_type=type(exc).__name__,
                    error_code=code if type(code) is int else None, **identity, **closure)
    if not closure["exited"] or not closure["exit_acknowledged"]:
        return dict(status="UNKNOWN", stage="exit", **identity, **closure)
    if serving is not True or version != "24.2.0":
        return dict(status="UNKNOWN", stage="health" if serving is not True else "version", **identity, **closure)
    return dict(status="PROBE_PASS", stage="completed", cores=1, **identity, **closure)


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


def check_license(*, ansys_root=None, license_file=None, store=None):
    from omp_platform.jobs.supervision import run_native_check

    return run_native_check("doctor", 1, lambda remaining: _probe(ansys_root, license_file, remaining), store=store)


def _probe(ansys_root, license_file, remaining):
    from omp_platform.jobs.batch_runner import BatchSubprocessRunner
    from omp_platform.store._external import begin_exposure

    # The bounded runner executes a file in a private cwd. Never inherit caller import paths.
    env = {"OPENBLAS_NUM_THREADS": "1", "PYTHONPATH": _PACKAGE_ROOT}
    if ansys_root:
        env["AWP_ROOT242"] = ansys_root
    endpoint = license_file or os.environ.get("ANSYSLMD_LICENSE_FILE")
    if endpoint:
        env["ANSYSLMD_LICENSE_FILE"] = endpoint
    runner = BatchSubprocessRunner(allowed_executables=[sys.executable])
    try:
        directory = tempfile.TemporaryDirectory(prefix="omp-probe-")
        try:
            exposure = begin_exposure()
            result = {}
            try:
                job = runner.run_batch(executable=sys.executable, script_path=__file__, work_dir=directory.name,
                                       payload={}, extra_env=env, timeout_s=min(135, remaining) if remaining else 135)
                if job.status == "completed" and job.result:
                    result = dict(job.result)
            finally:
                # A timeout, failed worker or lost receipt says nothing about the solver tree.
                if result == {"status": "UNKNOWN", "stage": "pyfluent_unavailable"}:
                    exposure.not_launched()
                else:
                    proof = result.pop("exit_proof", None)
                    observation = result.pop('observation', None)
                    if not exposure.complete(proof or observation) and result.get("status") == "PROBE_PASS":
                        result = dict(status="UNKNOWN", stage="exit", exited=False,
                                      product_version=result.get("product_version"), build_id=result.get("build_id"))
        finally:
            cleanup = _release(directory)
    except (OSError, UnicodeError) as exc:
        return dict(status="UNKNOWN", stage="worker", error_type=type(exc).__name__)
    if not result:
        return dict(status="UNKNOWN", stage="timeout" if job.status == "timeout" else "worker",
                    returncode=job.returncode, cleanup=cleanup)
    return dict(result, elapsed_s=job.elapsed_s, cleanup=cleanup)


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
