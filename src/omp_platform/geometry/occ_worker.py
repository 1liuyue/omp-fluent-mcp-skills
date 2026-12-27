"""Isolate OCCT's process-wide STEP length state, which persists after gmsh.finalize()."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile


def run_occ(step, request, controls, *, output=None):
    from omp_platform.jobs.batch_runner import BatchSubprocessRunner

    if output is not None and ('inputs' in (p.lower() for p in output.resolve().parts)
                               or output.suffix != '.msh' or output.exists()):
        raise ValueError('new_workspace_mesh_required')
    with tempfile.TemporaryDirectory(dir=output.parent if output else None, prefix='.occ-') as tmp:
        folder = Path(tmp)
        runner = BatchSubprocessRunner(allowed_executables=[sys.executable])
        result = runner.run_batch(
            executable=sys.executable, script_path=__file__, work_dir=folder, timeout_s=240,
            extra_env={'PYTHONPATH':str(Path(__file__).resolve().parents[2])},
            payload=dict(step=str(step.resolve(strict=True)), request=request.model_dump(),
                         controls=controls, mesh=output is not None))
        if result.status != 'completed' or not result.result:
            raise ValueError('geometry_worker_'+result.status)
        if 'error' in result.result:
            raise ValueError(result.result['error'])
        if output is not None:
            with (folder/'passage.msh').open('rb') as src, output.open('xb') as dest:
                shutil.copyfileobj(src, dest)
        return result.result


def _main():
    from omp_platform.geometry.pipe_ports import PortRequest, _recognize
    from omp_platform.meshing.junction import _mesh_junction

    parser = argparse.ArgumentParser()
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    payload = json.loads(args.job.read_bytes())
    step = Path(payload['step'])
    request = PortRequest.model_validate(payload['request'])
    try:
        if payload['mesh']:
            result = _mesh_junction(args.out.parent/'passage.msh', step, request, **payload['controls'])
        else:
            result = _recognize(step, request, **payload['controls'])
    except ValueError as exc:
        result = dict(error=str(exc))
    args.out.write_text(json.dumps(result, allow_nan=False), encoding='utf-8')


if __name__ == '__main__':
    _main()
