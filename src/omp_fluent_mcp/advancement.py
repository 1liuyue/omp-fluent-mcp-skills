"""One explicit study/campaign target. Ownership and execution stay with B3 and the Worker."""
from contextlib import contextmanager
from hashlib import sha256
import os
import stat

from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStoreError
from omp_platform.store._coordination import try_lock
from omp_platform.studies.members import member_assessment

from .cli_ops import admit_task


class AdvanceBusy(ValueError):
    """Another local launcher owns the queue-to-spawn interval."""


@contextmanager
def advancing(run):
    """Exclude competing launchers, not other points, for this single local Run.

    The kernel releases the lock on process exit. Never unlink a lock another
    launcher may have opened. This is not a Job lease or proof of solver exit.
    """
    # A cold/warm point need not exist yet. Its runs/ directory is already
    # shared by the project, including launchers with different TEMP roots.
    key = sha256(os.fsencode(os.path.normcase(run.name))).hexdigest()
    path = resolve_confined_path(run.parent / ('.omp-advance-' + key + '.lock'), [run.parent.parent])
    with path.open('a+b') as stream:
        if not try_lock(stream):
            raise AdvanceBusy('member_advance_busy')
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or not os.path.samestat(opened, path.lstat()):
            raise RunStoreError('invalid_member_lock')
        yield


def interrupted_completion(store, job):
    """The Saga won the commit race. A launcher cannot manufacture Job completion."""
    if job and job['state'] == 'completed' or not store.has_committed_solution():
        return None
    review = member_assessment(store)
    return dict(state='blocked', run=str(store.run_dir), selected=True, comparison_eligible=False,
                reason='job_reconciliation_required' if job else 'committed_without_job', assessment=review)


def admit_member(store, job, recheck, *, check_only=False, operation='solve'):
    """Recheck the selection after expensive host/source probes, before interval activation."""
    def current():
        recheck()
        if store.get_kv('solve_job') != job:
            raise ValueError('workflow_queue_changed')

    try:
        return admit_task(store.run_dir, operation=operation, check_only=check_only, verify_selection=current)
    except RunStoreError as exc:
        if str(exc) == 'task_stopped':
            stop = store.task_status()['stop']
            if stop and stop['scope'] in ('point', 'study'):
                raise RunStoreError(stop['scope'] + '_stopped') from exc
        raise


def advance_job(store, job, grant, *, queue, execute, recheck, resume=False):
    """Check the selected queue twice. Only the existing solve_control may create or retry a Job."""
    if recheck:
        recheck()
    if not grant or store.get_kv('solve_job') != job or store.get_active_grant() != grant:
        raise ValueError('workflow_job_or_grant_changed')
    if not job:
        job = queue('submit')
    elif resume and job['state'] in ('resumable', 'blocked'):
        job = queue('resume' if job['state'] == 'resumable' else 'retry')
    if recheck:
        recheck()
    current = store.get_kv('solve_job')
    if (not current or current != job or current['state'] != 'queued'
            or current['grant_id'] != grant['grant_id'] or store.get_active_grant() != grant):
        raise ValueError('workflow_queue_changed')
    store.verify_execution_interval(grant['grant_id'], ['solve'])
    store.check_execution_start()
    return execute(job)
