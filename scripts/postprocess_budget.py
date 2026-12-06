"""Sample Windows host headroom and limit only owned post-processing workers."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

import psutil

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from omp_platform.preflight import probe_host_bytes  # noqa: E402

GiB = 1024**3
SAMPLE_S = 0.25


def host(directory: Path) -> dict:
    return probe_host_bytes(directory)


def bounded_worker(run: Path, name: str, command: list[str], *, seconds: float, params: dict | None = None) -> dict:
    """Launch one worker, retain stdout/stderr and enforce all frozen stop conditions."""
    limits = {row['metric']: row['threshold'] for row in json.loads((run / 'run.json').read_text(encoding='utf-8'))['limits']['abort']}
    if not all(metric in limits and limits[metric] > 0 for metric in ('memory', 'commit', 'disk')) or seconds <= 0:
        raise ValueError('positive frozen memory, commit, disk and wall-clock limits are required')
    out = run / 'raw' / f'{name}.stdout'
    err = run / 'raw' / f'{name}.stderr'
    receipt = run / 'raw' / f'{name}.process.json'
    request = run / 'raw' / f'{name}.request.json'
    if params is not None:
        with request.open('x', encoding='utf-8') as stream:
            json.dump(params, stream, indent=2)
    start = monotonic()
    initial = host(run)
    minimum = initial.copy()
    peak_rss = None
    known: dict[int, psutil.Process] = {}

    def stop_reason() -> str | None:
        for key, metric in (('available_memory_bytes', 'memory'), ('available_commit_bytes', 'commit'), ('disk_free_bytes', 'disk')):
            if minimum[key] <= limits[metric]:
                return f'{key} <= {limits[metric]}'
        if monotonic() - start >= seconds:
            return f'wall clock >= {seconds} s'
        return None

    stopped = stop_reason()
    returncode = None
    survivors = []
    with out.open('xb') as stdout, err.open('xb') as stderr:
        if not stopped:
            with (request if params is not None else Path('NUL')).open('rb') as stdin:
                with subprocess.Popen(command, stdin=stdin, stdout=stdout, stderr=stderr) as proc:
                    try:
                        root = psutil.Process(proc.pid)
                        known[root.pid] = root
                        while proc.poll() is None:
                            try:
                                for child in root.children(recursive=True):
                                    known[child.pid] = child
                            except psutil.NoSuchProcess:
                                pass
                            rss = 0
                            for owned in known.values():
                                try:
                                    rss += owned.memory_info().rss
                                except psutil.NoSuchProcess:
                                    pass
                            peak_rss = rss if peak_rss is None else max(peak_rss, rss)
                            observed = host(run)
                            for key in ('available_memory_bytes', 'available_commit_bytes', 'disk_free_bytes'):
                                minimum[key] = min(minimum[key], observed[key])
                            stopped = stop_reason()
                            if stopped:
                                break
                            sleep(SAMPLE_S)
                    except psutil.NoSuchProcess:
                        pass
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                        returncode = proc.wait(timeout=10)
                        children = [p for p in known.values() if p.pid != proc.pid and p.is_running()]
                        for child in children:
                            try:
                                child.kill()
                            except psutil.NoSuchProcess:
                                pass
                        _, alive = psutil.wait_procs(children, timeout=10)
                        survivors = [child.pid for child in alive]
    result = {
        'command': command, 'stdin': str(request.relative_to(run)) if params is not None else None,
        'stdout': str(out.relative_to(run)), 'stderr': str(err.relative_to(run)),
        'returncode': returncode, 'stop_reason': stopped, 'owned_pids': sorted(known),
        'surviving_pids': survivors, 'elapsed_s': monotonic() - start, 'wall_clock_limit_s': seconds,
        'host_before': initial, 'host_sampled_low': minimum, 'peak_worker_tree_rss_bytes': peak_rss,
        'peak_definition': 'maximum concurrently sampled sum of process-tree Windows working sets; short-lived peaks may be missed',
        'sample_period_s': SAMPLE_S,
    }
    with receipt.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)
    return result
